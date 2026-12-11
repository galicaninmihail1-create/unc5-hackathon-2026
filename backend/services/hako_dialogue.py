"""Scoped projections and atomic dialogue responses for the shared Hako queue."""

import hashlib
import json
from datetime import UTC, datetime
from sqlite3 import Connection, Row
from uuid import UUID, uuid4

from backend.ai.hako_conversation import AuthorKind, Message
from backend.database.store import encode
from backend.services import hako_adaptation, hako_memory, hako_tool_profile, sync_publish
from backend.services.errors import DomainError, not_found

HISTORY_LIMIT = 12
HISTORY_MEMORY_REF_LIMIT = 32


def project_context(
    conn: Connection, project: str, actor: str, thread_id: str, source_id: str
) -> tuple[dict, str]:
    from backend.services import conversations

    access = conversations._access(conn, project, actor, thread_id)
    conn.row_factory = Row
    source = conn.execute(
        """SELECT * FROM chat_messages
           WHERE project_id=? AND thread_id=? AND id=? AND sequence>?
           AND author_kind='participant' AND author_id=?""",
        (project, thread_id, source_id, access.floor, str(access.member.membership_id)),
    ).fetchone()
    if source is None:
        raise not_found("Сообщение")
    task = conversations._task(conn, access, UUID(source["task_id"]) if source["task_id"] else None)
    if task:
        title = conn.execute(
            "SELECT json_extract(data,'$.title') FROM tasks WHERE project_id=? AND id=?",
            (project, str(task.object_id)),
        ).fetchone()[0]
        task_data = {"title": title, "revision": task.version}
    else:
        task_data = None
    private = access.thread.subject_id is not None
    floor = access.floor
    team_basis = None
    input_sequence = "m.sequence"
    if not private:
        audience = conn.execute(
            """SELECT m.id,m.role,a.team_floor,coalesce(e.version,0)
               FROM project_memberships m JOIN chat_admissions a ON a.membership_id=m.id
               LEFT JOIN sync_membership_epochs e ON e.membership_id=m.id
               WHERE m.project_id=? AND m.state='active' AND m.role IN ('member','teamlead')
               ORDER BY m.id""",
            (project,),
        ).fetchall()
        floor = max(row[2] for row in audience)
        if source["sequence"] <= floor:
            raise not_found("Сообщение")
        team_basis = {
            "audience_digest": hashlib.sha256(
                encode([list(row) for row in audience]).encode()
            ).hexdigest(),
            "first_sequence": source["sequence"],
            "source_ids": [source_id],
        }
        input_sequence = conversations.team_source_sequence("m")
    profile_version, profile = (
        hako_adaptation.declared_profile(conn, access.member, source["body"])
        if private
        else (None, {})
    )
    tools = (
        hako_tool_profile.declarations(conn, str(access.member.membership_id), access.epoch)
        if private
        else []
    )
    tool_basis = [[item["id"], item["version"]] for item in tools]
    messages = conn.execute(
        f"""SELECT m.id,m.reply_to,m.body,m.author_kind,{input_sequence} AS first_sequence,
                   json_extract(j.input,'$.profile_version') AS profile_version,
                   json_extract(j.input,'$.tool_basis') AS tool_basis
            FROM chat_messages m LEFT JOIN chat_answer_jobs l ON l.response_id=m.id
            LEFT JOIN ai_jobs j ON j.id=l.job_id
            WHERE m.thread_id=? AND ({input_sequence})>? AND m.sequence<?
            ORDER BY m.sequence DESC LIMIT ?""",
        (thread_id, floor, source["sequence"], HISTORY_LIMIT + 1),
    ).fetchall()
    history = []
    history_basis = set()
    for row in messages[:HISTORY_LIMIT]:
        if private:
            if row["profile_version"] is not None and row["profile_version"] != profile_version:
                continue
            if row["tool_basis"] is not None and json.loads(row["tool_basis"]) != tool_basis:
                continue
            basis = hako_memory.history_basis(conn, access.member, row, access.floor)
            if basis is None or len(history_basis | basis) > HISTORY_MEMORY_REF_LIMIT:
                continue
            history_basis.update(basis)
        if team_basis is not None:
            team_basis["source_ids"].append(row["id"])
            team_basis["first_sequence"] = min(team_basis["first_sequence"], row["first_sequence"])
        history.append({"body": row["body"], "author_kind": row["author_kind"]})
    history.reverse()
    context = {
        "request": source["body"],
        "history": history,
        "history_truncated": len(messages) > len(history) or floor > 0,
        "task": task_data,
    }
    memory_refs = []
    if private:
        if profile:
            context["declared_profile"] = profile
        if tools:
            context["tool_availability"] = [
                {key: item[key] for key in ("id", "basis", "availability", "access")}
                for item in tools
            ]
        if task and (
            diagnosis := hako_adaptation.task_diagnosis(
                conn, access.member, access.role, access.epoch, task
            )
        ):
            context["task_diagnosis"] = diagnosis
        memory = hako_memory.projection(conn, access.member, source["body"], access.floor)
        context["memory"] = [
            {key: item[key] for key in ("category", "kind", "body")} for item in memory
        ]
        memory_refs = [[item["id"], item["version"]] for item in memory]
    text = encode(context)
    return {
        **({"team_basis": team_basis} if team_basis is not None else {}),
        **({"profile_version": profile_version} if profile_version is not None else {}),
        **({"tool_basis": tool_basis} if tool_basis else {}),
        "thread_id": thread_id,
        "source_id": source_id,
        "member_id": str(access.member.membership_id),
        "epoch": access.epoch,
        "floor": access.floor,
        "window_end": source["sequence"],
        "task_id": source["task_id"],
        "memory_refs": memory_refs,
        "history_memory_refs": [list(ref) for ref in sorted(history_basis)],
        "projection_digest": hashlib.sha256(text.encode()).hexdigest(),
    }, text


def publish_answer(conn: Connection, job: Row, result: dict, now: float) -> None:
    from backend.services import conversations

    link = conn.execute(
        "SELECT * FROM chat_answer_jobs WHERE job_id=? AND project_id=?",
        (job["id"], job["project_id"]),
    ).fetchone()
    if link is None or link["response_id"] is not None:
        raise DomainError("context_changed", "Основания ответа изменились.")
    scope = conversations._access(conn, job["project_id"], job["actor_id"], link["thread_id"])
    origin = conn.execute(
        "SELECT task_id FROM chat_messages WHERE id=?", (link["source_id"],)
    ).fetchone()
    sequence = conn.execute(
        "UPDATE chat_threads SET last_sequence=last_sequence+1 WHERE id=? RETURNING last_sequence",
        (scope.thread_id,),
    ).fetchone()[0]
    message = Message(
        uuid4(),
        scope.thread,
        sequence,
        datetime.fromtimestamp(now, UTC),
        result["body"],
        AuthorKind.HAKO,
        task_id=UUID(origin[0]) if origin[0] else None,
        reply_to=UUID(link["source_id"]),
        ai_job_id=UUID(job["id"]),
    )
    at = message.created_at.isoformat()
    conn.execute(
        """INSERT INTO chat_messages
           (id,project_id,thread_id,sequence,author_kind,created_at,body,task_id,reply_to,history_key)
           VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (
            str(message.id),
            job["project_id"],
            scope.thread_id,
            sequence,
            message.author_kind,
            at,
            message.body,
            origin[0],
            link["source_id"],
            uuid4().hex,
        ),
    )
    conn.execute(
        "UPDATE chat_answer_jobs SET response_id=? WHERE job_id=?", (str(message.id), job["id"])
    )
    if scope.thread.subject_id is not None:
        hako_memory.propose(
            conn, scope.member, scope.thread_id, link["source_id"], result.get("memory")
        )
    else:
        basis = json.loads(job["input"])["team_basis"]
        conn.execute(
            """INSERT INTO chat_team_answer_basis (thread_id,response_id,first_sequence,source_ids)
               VALUES (?,?,?,?)""",
            (
                scope.thread_id,
                str(message.id),
                basis["first_sequence"],
                encode(basis["source_ids"]),
            ),
        )
    channel = (
        sync_publish.personal(link["member_id"]) if scope.thread.subject_id is not None else "team"
    )
    sync_publish.publish(
        conn, job["project_id"], channel, "chat_changed", None, None, None, str(uuid4()), at
    )
