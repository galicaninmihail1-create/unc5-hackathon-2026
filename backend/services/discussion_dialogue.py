"""Project permitted discussion material for the existing conversation queue."""

import hashlib
import json
from datetime import UTC, datetime
from sqlite3 import Connection, Row
from uuid import uuid4

from backend.database.store import encode
from backend.services.errors import DomainError, not_found


def reply_visible(alias: str) -> str:
    """An answer is valid for its original audience, including an unchanged archive."""
    return f"""({alias}.is_hako=0 OR EXISTS (
        SELECT 1 FROM discussion_answer_jobs l JOIN ai_jobs j ON j.id=l.job_id
        JOIN discussions g ON g.id=l.thread_id AND g.project_id=l.project_id
        WHERE l.response_id={alias}.id AND j.state='succeeded'
          AND g.roster_version=json_extract(j.input,'$.group_basis.roster_version')
              + CASE WHEN g.state='archived' THEN 1 ELSE 0 END
          AND NOT EXISTS (
              SELECT 1 FROM json_each(j.input,'$.group_basis.period_ids') ref
              LEFT JOIN discussion_periods p ON p.id=ref.value AND p.discussion_id=g.id
                 AND p.ended_reason IS NULL
              LEFT JOIN project_memberships m ON m.id=p.member_id AND m.state='active'
                 AND m.role IN ('teamlead','member')
              LEFT JOIN sync_membership_epochs e ON e.membership_id=m.id
              WHERE m.id IS NULL OR p.membership_epoch<>coalesce(e.version,0)
          )
          AND NOT EXISTS (
              SELECT 1 FROM json_each(j.input,'$.group_basis.source_ids') ref
              LEFT JOIN discussion_messages src ON src.id=ref.value AND src.discussion_id=g.id
              WHERE src.id IS NULL
          )
    ))"""


def installed(conn: Connection) -> bool:
    return conn.execute("PRAGMA user_version").fetchone()[0] >= 36


def accessible_message(conn: Connection, group: str, period: Row, message: str) -> Row | None:
    visible = reply_visible("m") if installed(conn) else "1"
    return conn.execute(
        f"""SELECT m.* FROM discussion_messages m
            WHERE m.discussion_id=? AND m.id=? AND m.sequence>?
              AND m.sequence<=coalesce(?,m.sequence) AND {visible}""",
        (group, message, period["floor"], period["ceiling"]),
    ).fetchone()


def project_context(
    conn: Connection,
    project: str,
    actor: str,
    group: str,
    source_id: str,
    period_id: str,
    requested_at: float | None = None,
) -> tuple[dict, str]:
    from backend.services import discussions
    from backend.services.hako_dialogue import _help_controls, _team_task

    member, _, epoch = discussions._actor(conn, project, actor)
    discussion, period = discussions._access(conn, project, group, member)
    if period["id"] != period_id:
        raise DomainError("version_conflict", "Допуск изменился.")
    if discussion["state"] != "active" or period["ceiling"] is not None:
        raise DomainError("discussion_read_only", "Обсуждение доступно только для чтения.")
    problem = discussions._working_problem(conn, project, discussion["issue_id"])
    if problem is None:
        raise DomainError("context_changed", "Основания помощи изменились.")
    audience = discussions._periods(conn, project, group).values()
    audience = [entry for entry in audience if entry["ceiling"] is None]
    floor = max(entry["floor"] for entry in audience)
    source = conn.execute(
        """SELECT * FROM discussion_messages WHERE discussion_id=? AND project_id=? AND id=?
           AND is_hako=0 AND author_id=? AND sequence>?""",
        (group, project, source_id, member, floor),
    ).fetchone()
    if source is None:
        raise not_found("Сообщение")
    rows = conn.execute(
        """SELECT id,body FROM discussion_messages WHERE discussion_id=? AND is_hako=0
           AND sequence>? AND sequence<? ORDER BY sequence DESC LIMIT 7""",
        (group, floor, source["sequence"]),
    ).fetchall()
    history = rows[:6]
    task = _team_task(conn, project, problem["task_id"])
    projected = {
        "request": source["body"],
        "history": [
            {"body": entry["body"], "author_kind": "participant"} for entry in reversed(history)
        ],
        "history_truncated": len(rows) > len(history) or floor > 0,
        "task": task,
        "problem": {"kind": problem["kind"], "description": problem["description"]},
    }
    source_time = datetime.fromtimestamp(source["created_at"], UTC).isoformat()
    controls, signal = _help_controls(
        conn,
        project,
        actor,
        epoch,
        source["body"],
        requested_at if requested_at is not None else source["created_at"],
        problem["task_id"],
        group,
        source_id,
    )
    if controls:
        projected["help_policy"] = controls
    text = encode(projected)
    return {
        "thread_id": group,
        "source_id": source_id,
        "member_id": member,
        "epoch": epoch,
        "task_id": problem["task_id"],
        "source_time": source_time,
        "group_basis": {
            "period_id": period_id,
            "period_ids": sorted(entry["id"] for entry in audience),
            "roster_version": discussion["roster_version"],
            "source_ids": [source_id, *(entry["id"] for entry in history)],
        },
        **({"help_request": signal} if signal else {}),
        "projection_digest": hashlib.sha256(text.encode()).hexdigest(),
    }, text


def publish_answer(conn: Connection, job: Row, result: dict, now: float) -> None:
    from backend.services import discussions

    scope = json.loads(job["input"])
    group = scope["thread_id"]
    response = str(uuid4())
    sequence = conn.execute(
        """UPDATE discussions SET last_sequence=last_sequence+1
           WHERE id=? AND project_id=? RETURNING last_sequence""",
        (group, job["project_id"]),
    ).fetchone()[0]
    conn.execute(
        """INSERT INTO discussion_messages
           (id,discussion_id,project_id,sequence,author_id,body,reply_to,created_at,is_hako)
           VALUES (?,?,?,?,?,?,?,?,1)""",
        (
            response,
            group,
            job["project_id"],
            sequence,
            scope["member_id"],
            discussions._text(result["body"], 4000),
            scope["source_id"],
            int(now),
        ),
    )
    conn.execute(
        "UPDATE discussion_answer_jobs SET response_id=? WHERE job_id=?", (response, job["id"])
    )
    discussions._event(
        conn, job["project_id"], discussions._periods(conn, job["project_id"], group), int(now)
    )
