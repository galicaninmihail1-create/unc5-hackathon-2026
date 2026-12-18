"""Scoped projections and atomic dialogue responses for the shared Hako queue."""

import hashlib
import json
from datetime import UTC, datetime
from sqlite3 import Connection, Row
from uuid import UUID, uuid4

from backend.ai.hako_assistance import boundary, request_signal
from backend.ai.hako_conversation import AuthorKind, Message
from backend.database.store import encode
from backend.services import hako_adaptation, hako_memory, hako_tool_profile, sync_publish
from backend.services.errors import DomainError, not_found

HISTORY_LIMIT = 12
HISTORY_MEMORY_REF_LIMIT = 32


def project_context(
    conn: Connection,
    project: str,
    actor: str,
    thread_id: str,
    source_id: str,
    guide: dict | None = None,
    requested_at: float | None = None,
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
    training = bool(guide and guide["purpose"] == "defense_review")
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
        if private and not training
        else (None, {})
    )
    tools = (
        hako_tool_profile.declarations(conn, str(access.member.membership_id), access.epoch)
        if private and not training
        else []
    )
    tool_basis = [[item["id"], item["version"]] for item in tools]
    messages = conn.execute(
        f"""SELECT m.id,m.reply_to,m.body,m.author_kind,{input_sequence} AS first_sequence,
                   json_extract(j.input,'$.profile_version') AS profile_version,
                   json_extract(j.input,'$.tool_basis') AS tool_basis,
                   json_extract(j.input,'$.competence_context') AS competence_context
            FROM chat_messages m LEFT JOIN chat_answer_jobs l ON l.response_id=m.id
            LEFT JOIN ai_jobs j ON j.id=l.job_id
            WHERE m.thread_id=? AND ({input_sequence})>? AND m.sequence<?
            ORDER BY m.sequence DESC LIMIT ?""",
        (thread_id, floor, source["sequence"], 0 if training else HISTORY_LIMIT + 1),
    ).fetchall()
    history = []
    external_roots = {}
    history_basis = set()
    for row in messages[:HISTORY_LIMIT]:
        if private:
            if row["competence_context"]:
                continue
            if row["profile_version"] is not None and row["profile_version"] != profile_version:
                continue
            if row["tool_basis"] is not None and json.loads(row["tool_basis"]) != tool_basis:
                continue
            basis = hako_memory.history_basis(conn, access.member, row, access.floor)
            if basis is None or len(history_basis | basis) > HISTORY_MEMORY_REF_LIMIT:
                continue
        if row["author_kind"] == "hako":
            roots = conversations.response_lineage(conn, thread_id, row["id"])
            if roots is None:
                continue
            external_roots.update(roots)
        if private:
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
    chosen_task = guide.get("task_id") if guide else None
    if chosen_task and source["task_id"] and chosen_task != source["task_id"]:
        raise DomainError("context_changed", "Основание помощи изменилось.")
    controls, signal = _help_controls(
        conn,
        project,
        actor,
        access.epoch,
        source["body"],
        requested_at
        if requested_at is not None
        else datetime.fromisoformat(source["created_at"]).timestamp(),
        chosen_task or source["task_id"],
        thread_id,
        source_id,
        guide,
    )
    if controls:
        context["help_policy"] = controls
    if guide and guide["purpose"] == "decision_review":
        from backend.services.hako_decision_context import projection

        context["decision_basis"] = projection(conn, project, source["created_at"])
    if guide and guide.get("task_id") and task_data is None:
        context["task"] = _team_task(conn, project, guide["task_id"])
    if guide and guide["purpose"] == "external_prompt":
        from backend.services import hako_work_package

        task_id = guide.get("task_id") or source["task_id"]
        if not task_id:
            raise DomainError("work_package_task_required", "Укажите задачу рабочего пакета.", 422)
        kind = guide.get("package_kind") or "task"
        if not private and kind != "task":
            raise not_found("Рабочий пакет")
        manifest = hako_work_package.issue(
            # Private guidance below respects the requested depth. Shared prompts never inherit it.
            conn,
            project,
            actor,
            task_id,
            kind=kind,
            tool=guide.get("tool"),
            adaptive=False,
        )["manifest"]
        if not private:
            manifest.pop("tool_declaration", None)
        context["work_package"] = manifest
    elif guide and (guide.get("tool") or guide.get("package_kind")):
        raise DomainError("work_package_tool_scope", "Выберите подготовку внешнего промпта.", 422)
    if guide:
        if guide["purpose"] == "defense_review":
            from backend.services import defense_training

            context["defense_question"] = defense_training.question(
                conn, project, actor, guide, source, access, requested_at, team_basis
            )
        elif guide.get("practice_id") or guide.get("question_index") is not None:
            raise DomainError(
                "defense_review_required", "Выберите проверку тренировочного ответа.", 422
            )
    memory_refs = []
    if private and not training:
        if profile:
            context["declared_profile"] = profile
        if target := chosen_task or source["task_id"]:
            context["competence"] = hako_adaptation.competence(
                conn,
                project,
                str(access.member.membership_id),
                access.role,
                target,
                epoch=access.epoch,
                mode=guide.get("mode") if guide else None,
                at=datetime.fromisoformat(source["created_at"]),
            )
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
    if training and context["defense_question"].get("previous_feedback"):
        linked = conn.execute(
            "SELECT json_extract(snapshot, '$.last_response') FROM defense_records "
            "WHERE project_id=? AND id=? AND kind='practice'",
            (project, guide["practice_id"]),
        ).fetchone()
        roots = linked and conversations.response_lineage(conn, thread_id, linked[0])
        if roots is None:
            raise DomainError("context_changed", "Основание тренировки изменилось.")
        external_roots.update(roots)
    text = encode(context)
    return {
        **(
            {"external_dependencies": [[k, v] for k, v in sorted(external_roots.items())]}
            if external_roots
            else {}
        ),
        **({"guide": guide} if guide else {}),
        **({"help_request": signal} if signal else {}),
        **({"team_basis": team_basis} if team_basis is not None else {}),
        **({"profile_version": profile_version} if profile_version is not None else {}),
        **({"tool_basis": tool_basis} if tool_basis else {}),
        **({"competence_context": True} if "competence" in context else {}),
        "thread_id": thread_id,
        "source_id": source_id,
        "source_time": source["created_at"],
        "member_id": str(access.member.membership_id),
        "epoch": access.epoch,
        "floor": access.floor,
        "window_end": source["sequence"],
        "task_id": source["task_id"],
        "memory_refs": memory_refs,
        "history_memory_refs": [list(ref) for ref in sorted(history_basis)],
        "projection_digest": hashlib.sha256(text.encode()).hexdigest(),
    }, text


def _team_task(conn: Connection, project: str, task_id: str) -> dict:
    from backend.services.planning import _require_working_task

    task = _require_working_task(conn, project, task_id)
    return {
        "title": task["title"],
        "revision": task["version"],
        "status": task["status"],
        "expected_result": task["expected_result"],
        "direction": task["direction"],
    }


def _prior_help(conn, project, actor, epoch, thread_id, source_id, requested_at):
    """Only anonymous unit tags and a bit for an actually supplied example. Never fetch prose."""
    from backend.services import discussion_dialogue

    group = ""
    if discussion_dialogue.installed(conn):
        group = """
          OR EXISTS(SELECT 1 FROM discussion_answer_jobs a
                    JOIN discussion_messages m ON m.id=a.response_id
                    WHERE a.job_id=j.id AND instr(m.body,char(96,96,96))>0)
        """
    rows = conn.execute(
        f"""SELECT json_extract(j.input,'$.help_request'),
            (EXISTS(SELECT 1 FROM chat_answer_jobs a JOIN chat_messages m ON m.id=a.response_id
                    WHERE a.job_id=j.id AND instr(m.body,char(96,96,96))>0) {group})
            FROM ai_jobs j
            WHERE j.project_id=? AND j.actor_id=? AND j.operation='conversation'
              AND json_extract(j.input,'$.epoch')=?
              AND j.rowid < coalesce((
                 SELECT current.rowid FROM ai_jobs current
                 WHERE current.project_id=j.project_id AND current.actor_id=j.actor_id
                   AND current.operation='conversation'
                   AND json_extract(current.input,'$.thread_id')=?
                   AND json_extract(current.input,'$.source_id')=?
              ), 9223372036854775807)
              AND j.created_at>?
              AND json_type(j.input,'$.help_request')='object'
            ORDER BY j.rowid DESC""",
        (project, actor, epoch, thread_id, source_id, requested_at - 86400),
    )
    return [json.loads(data) | {"delivered": bool(delivered)} for data, delivered in rows]


def _help_controls(
    conn, project, actor, epoch, body, requested_at, task_id, thread_id, source_id, guide=None
):
    from backend.services.sync_feed import encode_cursor

    signal, units = request_signal(body)
    # A legitimate agent prompt cannot serve a work artifact and isn't a generated fragment.
    if guide and guide["purpose"] != "work_help":
        signal, units = None, ()
    fingerprinted = sorted(
        hashlib.sha256(
            encode_cursor(conn, "assistance-unit", [project, actor, epoch, unit]).encode()
        ).hexdigest()
        for unit in units
    )
    request_ref = {"signal": signal, "units": fingerprinted, "task_id": task_id} if signal else None
    prior = []
    if signal in {"fragment", "unit"}:
        prior = _prior_help(conn, project, actor, epoch, thread_id, source_id, requested_at)
    limited = boundary(signal, set(fingerprinted), prior)
    if not guide and not limited and signal not in {"unit", "example", "fix"}:
        return None, request_ref
    return {
        "scope": "guidance_only" if limited else "bounded",
        "mode": guide["mode"] if guide else "practice",
        "purpose": guide["purpose"] if guide else "work_help",
    }, request_ref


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
    training = json.loads(job["input"]).get("guide", {}).get("purpose") == "defense_review"
    if training:
        from backend.services import defense_training

        defense_training.advance(conn, job, str(message.id), sequence, result)
    if scope.thread.subject_id is not None and not training:
        hako_memory.propose(
            conn, scope.member, scope.thread_id, link["source_id"], result.get("memory")
        )
    elif scope.thread.subject_id is None:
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
