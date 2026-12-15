"""Project permitted discussion material for the existing conversation queue."""

import hashlib
import json
from datetime import UTC, datetime
from sqlite3 import Connection, Row
from uuid import uuid4

from backend.database.store import encode
from backend.services.errors import DomainError, not_found


def installed(conn: Connection) -> bool:
    return conn.execute("PRAGMA user_version").fetchone()[0] >= 36


def _digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def _summary_sources(conn, project, group, audience, guide):
    from backend.services import discussion_excerpts

    if guide is None:
        return []
    if not isinstance(guide, dict):
        raise not_found("Основание сводки")
    grants = guide.get("excerpt_ids")
    if (
        guide.get("purpose") != "discussion_summary"
        or not isinstance(grants, list)
        or not 1 <= len(grants) <= 32
        or not all(isinstance(item, str) for item in grants)
        or len(grants) != len(set(grants))
    ):
        raise not_found("Основание сводки")
    periods = {p["id"] for p in audience}
    shared = []
    for grant in grants:
        approved = {
            r[0]
            for r in conn.execute(
                "SELECT period_id FROM discussion_excerpt_recipients WHERE grant_id=?", (grant,)
            )
        }
        if approved != periods:
            raise not_found("Основание сводки")
        quote = discussion_excerpts.allowed_excerpt(conn, project, group, grant, audience[0]["id"])
        if quote["purpose"] != "summary":
            raise not_found("Основание сводки")
        receipt = conn.execute(
            """SELECT author_period_id,source_id,source_digest,start_offset,end_offset,version
               FROM discussion_excerpt_grants WHERE id=?""",
            (grant,),
        ).fetchone()
        shared.append((quote["body"], list(receipt)))
    return shared


def _work_facts(conn: Connection, project: str, task_id: str) -> dict:
    """Confirmed work facts, separate from chat messages and private profiles."""
    from backend.services.planning import _require_working_task

    task = _require_working_task(conn, project, task_id)
    summary = task.get("result")
    current = task.get("current_result")
    confirmed_result = (
        {"id": current["id"], "version": current["version"]}
        if current and summary and summary.get("confirmation_current")
        else None
    )
    approved_revisions = [
        row[0]
        for row in conn.execute(
            """SELECT id FROM technical_revisions r
               WHERE project_id=? AND state='approved' AND EXISTS (
                   SELECT 1 FROM json_tree(r.data) WHERE atom=?)
               ORDER BY id""",
            (project, task_id),
        )
    ]
    return {
        "basis": "confirmed_work",
        "task_status": task["status"],
        "task_revision": task["version"],
        "unmet_dependency_ids": sorted(task.get("unmet_dependency_ids", [])),
        "confirmed_result": confirmed_result,
        "approved_technical_revision_ids": approved_revisions,
    }


def _proof(audience, sources, task, problem, guide, quotes, work_facts=None):
    # Keep a version fingerprint and explicit source bindings. Never persist
    # another copy of a private quotation or the temporary provider prompt.
    return _digest(
        [
            sorted([p["id"], p["member_id"], p["membership_epoch"], p["floor"]] for p in audience),
            [[m[k] for k in ("id", "sequence", "author_id", "body", "reply_to")] for m in sources],
            task,
            dict(problem),
            guide,
            quotes,
            work_facts,
        ]
    )


def answer_visible(conn, group, period, message):
    """Revalidate the whole original audience and basis, also on archive reads."""
    from backend.services import discussions
    from backend.services.hako_dialogue import _team_task

    item = conn.execute(
        """SELECT j.input,l.project_id,l.source_id,g.issue_id,g.state,g.roster_version,
                  l.member_id,j.id,j.fingerprint
           FROM discussion_answer_jobs l JOIN ai_jobs j ON j.id=l.job_id
           JOIN discussions g ON g.id=l.thread_id AND g.project_id=l.project_id
           JOIN project_memberships actor ON actor.id=l.member_id AND actor.user_id=j.actor_id
           WHERE l.thread_id=? AND l.response_id=? AND j.state='succeeded'
             AND j.project_id=g.project_id AND j.operation='conversation'""",
        (group, message),
    ).fetchone()
    if not item:
        return False
    from backend.services.external_processing import current_receipt, verified_history_origin

    data, project, question, issue, state, roster, author, job, fingerprint = item
    if not verified_history_origin(conn, job, data, fingerprint) or not current_receipt(conn, job):
        return False
    payload = json.loads(data)
    if not isinstance(payload, dict) or not isinstance(payload.get("group_basis"), dict):
        return False
    basis = payload["group_basis"]
    periods = basis.get("period_ids")
    refs = basis.get("source_ids")
    if (
        state not in {"active", "archived"}
        or basis.get("roster_version") != roster - int(state == "archived")
        or not isinstance(periods, list)
        or period["id"] not in periods
        or not isinstance(refs, list)
        or not refs
        or len(refs) > 7
        or refs[0] != question
        or payload.get("source_id") != question
        or payload.get("thread_id") != group
        or payload.get("member_id") != author
        or not all(isinstance(ref, str) for ref in periods + refs)
        or not basis.get("proof")
        or basis.get("period_id") not in periods
    ):
        return False
    active = discussions._periods(conn, project, group).values()
    audience = [p for p in active if p["id"] in periods]
    if not any(
        p["id"] == basis["period_id"]
        and p["member_id"] == author
        and p["membership_epoch"] == payload.get("epoch")
        for p in audience
    ):
        return False
    if len(audience) != len(periods) or (
        state == "active" and {p["id"] for p in active if p["ceiling"] is None} != set(periods)
    ):
        return False
    floor = max(p["floor"] for p in audience)
    sources = conn.execute(
        """SELECT * FROM discussion_messages WHERE discussion_id=? AND project_id=?
           AND is_hako=0 AND sequence>? AND id IN (SELECT value FROM json_each(?))
           ORDER BY sequence DESC""",
        (group, project, floor, encode(refs)),
    ).fetchall()
    if (
        [m["id"] for m in sources] != refs
        or sources[0]["author_id"] != author
        or any(p["ceiling"] is not None and p["ceiling"] < sources[0]["sequence"] for p in audience)
    ):
        return False
    problem = discussions._working_problem(conn, project, issue)
    if problem is None:
        return False
    try:
        task = _team_task(conn, project, problem["task_id"])
        facts = _work_facts(conn, project, problem["task_id"])
        guide = payload.get("guide")
        quotes = _summary_sources(conn, project, group, audience, guide)
    except DomainError:
        return False
    return basis["proof"] == _proof(audience, sources, task, problem, guide, quotes, facts)


def accessible_message(conn: Connection, group: str, period: Row, message: str) -> Row | None:
    row = conn.execute(
        """SELECT m.* FROM discussion_messages m
            WHERE m.discussion_id=? AND m.id=? AND m.sequence>?
              AND m.sequence<=coalesce(?,m.sequence)""",
        (group, message, period["floor"], period["ceiling"]),
    ).fetchone()
    if (
        row
        and "is_hako" in row.keys()
        and row["is_hako"]
        and not answer_visible(conn, group, period, message)
    ):
        return None
    return row


def introduction(conn, project, actor, group):
    """A newly admitted person starts with public work facts, never chat history."""
    from backend.services import discussions
    from backend.services.hako_dialogue import _team_task

    member, _, _ = discussions._actor(conn, project, actor)
    room, period = discussions._access(conn, project, group, member)
    problem = discussions._working_problem(conn, project, room["issue_id"])
    if not problem or room["state"] != "active" or period["ceiling"] is not None:
        raise not_found("Вводная")
    task = _team_task(conn, project, problem["task_id"])
    return {
        "task_title": task["title"],
        "task_status": task["status"],
        "expected_result": task["expected_result"],
        "problem": problem["description"],
    }


def project_context(
    conn: Connection,
    project: str,
    actor: str,
    group: str,
    source_id: str,
    period_id: str,
    requested_at: float | None = None,
    guide: dict | None = None,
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
        """SELECT * FROM discussion_messages WHERE discussion_id=? AND is_hako=0
           AND sequence>? AND sequence<? ORDER BY sequence DESC LIMIT 7""",
        (group, floor, source["sequence"]),
    ).fetchall()
    history = rows[:6]
    task = _team_task(conn, project, problem["task_id"])
    facts = _work_facts(conn, project, problem["task_id"])
    projected = {
        "request": source["body"],
        "history": [
            {"body": entry["body"], "author_kind": "participant"} for entry in reversed(history)
        ],
        "history_truncated": len(rows) > len(history) or floor > 0,
        "task": task,
        "work_facts": facts,
        "problem": {
            "kind": problem["kind"],
            "description": problem["description"],
            "basis": "reported_blocker",
        },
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
    quotes = _summary_sources(conn, project, group, audience, guide)
    if quotes:
        projected["summary"] = {
            "purpose": "discussion_summary",
            "authorized_excerpts": [body for body, _ in quotes],
        }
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
            "proof": _proof(audience, [source, *history], task, problem, guide, quotes, facts),
        },
        **({"guide": guide} if guide else {}),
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
        conn,
        job["project_id"],
        (
            member
            for member, period in discussions._periods(conn, job["project_id"], group).items()
            if period["ceiling"] is None
        ),
        int(now),
    )
