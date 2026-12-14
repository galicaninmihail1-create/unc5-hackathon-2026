"""Route explicit questions without giving recipients access to private histories."""

import hashlib
import json
from datetime import UTC, datetime
from sqlite3 import Connection, Row
from time import time
from uuid import uuid4

from backend.ai.hako_context import check_material
from backend.database.defense import project_completed
from backend.database.membership import live_project
from backend.database.store import encode
from backend.services import governance_policy, mentor_documents, sync_publish
from backend.services.addressed import Addressed
from backend.services.errors import DomainError, not_found
from backend.services.planning import _require_working_task


def _task(conn, project, task_id):
    return _require_working_task(conn, project, task_id) if task_id else None


def _grant(conn, project, member, epoch, now, identifier=None):
    row = conn.execute(
        """SELECT id FROM governance_delegations WHERE project_id=? AND recipient_id=?
           AND membership_epoch=? AND scope='team_mentor' AND accepted_at IS NOT NULL
           AND revoked_at IS NULL AND expires_at>? AND (? IS NULL OR id=?)
           ORDER BY accepted_at DESC,id LIMIT 1""",
        (project, member, epoch, now, identifier, identifier),
    ).fetchone()
    return row[0] if row else None


def _routing(conn, project, task, asker, now):
    authority = governance_policy.read(conn, project, now)
    routed = []
    for member, role, epoch in conn.execute(
        """SELECT m.id,m.role,coalesce(e.version,0) FROM project_memberships m
           LEFT JOIN sync_membership_epochs e ON e.membership_id=m.id
           WHERE m.project_id=? AND m.state='active' ORDER BY m.id""",
        (project,),
    ):
        if member == asker:
            continue
        if role == "mentor":
            if task and task["reviewer_membership_id"] == member:
                routed.append([member, epoch, "task", None])
            elif identifier := _grant(conn, project, member, epoch, now):
                routed.append([member, epoch, "team", identifier])
        elif member == authority.leader:
            routed.append([member, epoch, "lead", None])
        elif task and task["assignee_membership_id"] == member:
            routed.append([member, epoch, "responsible", task["assignment_version"]])
    return routed


def _authorized(conn, row, member, role, epoch, now):
    if row["asker_id"] == member and row["asker_epoch"] == epoch:
        return "asker"
    project = row["project_id"]
    for target, recorded_epoch, scope, grant in json.loads(row["audience"]):
        if (target, recorded_epoch) != (member, epoch):
            continue
        if (
            scope == "team"
            and role == "mentor"
            and _grant(conn, project, member, epoch, now, grant)
        ):
            return "receiver"
        if scope == "lead" and role == "teamlead":
            if governance_policy.read(conn, project, now).leader == member:
                return "receiver"
        if scope in {"task", "responsible"}:
            try:
                task = _task(conn, project, row["task_id"])
            except DomainError:
                return None
            if scope == "task" and role == "mentor" and task["reviewer_membership_id"] == member:
                return "receiver"
            if (
                scope == "responsible"
                and task["assignee_membership_id"] == member
                and (grant is None or grant == task["assignment_version"])
            ):
                return "receiver"
    return None


def _row(conn, project, question):
    cursor = conn.cursor()
    cursor.row_factory = Row
    return cursor.execute(
        "SELECT * FROM mentor_questions WHERE project_id=? AND id=?", (project, question)
    ).fetchone()


def _receivers(conn, row, people, now):
    return {
        member: (scope, grant)
        for member, epoch, scope, grant in json.loads(row["audience"])
        if member in people
        and people[member][2] == epoch
        and _authorized(conn, row, member, people[member][1], epoch, now) == "receiver"
    }


def _view(conn, row, access, now):
    project = row["project_id"]
    stored = json.loads(row["sources"])
    answered = row["answer"] is not None
    status = "answered" if answered else "routed"
    details = {}
    if isinstance(stored, dict):
        recipients = _receivers(conn, row, sync_publish.roster(conn, project), now)
        human = row["answered_by"]
        document = stored.get("document")
        if document:
            channel = "document"
        elif any(target[0] in {"task", "team"} for target in recipients.values()):
            channel = "mentor"
        elif recipients:
            channel = "responsible"
        else:
            channel = "no_channel"
            if not answered:
                status = "no_channel"
        versions = stored["versions"]
        current = mentor_documents.versions(conn, project)
        details = {
            "details": {
                **stored["request"],
                "created_at": row["created_at"],
                "asker_membership_id": row["asker_id"],
                "checked_case_id": versions["case_version_id"],
                "checked_revision_id": versions["revision_id"],
                "channel": channel,
                "answer_source": document["kind"] if document else "human" if human else None,
                "source_id": document["source_id"] if document else human,
                "source_label": stored.get("label") if human else None,
                "answered_at": stored.get("answered_at") if answered else None,
                "source_current": versions == current and (not human or human in recipients),
            }
        }
    return {
        "question_id": row["id"],
        "version": row["version"],
        "task_id": row["task_id"],
        "text": row["text"],
        "answer": row["answer"],
        "source_refs": stored["references"] if isinstance(stored, dict) else stored,
        "status": status,
        "allowed_actions": ["reply"]
        if access == "receiver" and not answered and not project_completed(conn, project)
        else [],
        **details,
    }


def _affected(conn, row, people):
    # A linked requirement can affect people outside the original question.
    # Notify them of a change only. Never grant them the private exchange.
    from backend.services.verification import verification_context

    sources = json.loads(row["sources"])
    refs = {
        s["requirement_id"]
        for s in (sources["references"] if isinstance(sources, dict) else sources)
    }
    if not row["task_id"] and not refs:
        return []
    tasks = verification_context(conn, row["project_id"])[2]
    return [
        [task["id"], task["assignment_version"], person, people[person][2]]
        for task in tasks.values()
        if task["id"] == row["task_id"] or refs.intersection(task["requirement_ids"])
        for person in (task["assignee_membership_id"], *task["additional_assignee_membership_ids"])
        if person in people and people[person][1] in {"member", "teamlead"}
    ]


def refresh(conn: Connection, project: str, now: int | None = None) -> None:
    if conn.execute("PRAGMA user_version").fetchone()[0] < 44:
        return
    if not conn.execute(
        """SELECT 1 FROM mentor_questions WHERE project_id=?
            UNION ALL SELECT 1 FROM addressed_access
            WHERE project_id=? AND channel='mentor_questions' LIMIT 1""",
        (project, project),
    ).fetchone():
        return
    now = int(time()) if now is None else now
    people = sync_publish.roster(conn, project)
    notices = Addressed(conn, project, "mentor_questions", now, people)
    if live_project(conn, project) and not project_completed(conn, project):
        cursor = conn.cursor()
        cursor.row_factory = Row
        for row in cursor.execute(
            "SELECT * FROM mentor_questions WHERE project_id=? AND json_type(sources)='object'",
            (project,),
        ):
            asker = row["asker_id"]
            if (
                asker not in people
                or people[asker][2] != row["asker_epoch"]
                or not json.loads(row["audience"])
            ):
                continue
            recipients = _receivers(conn, row, people, now)
            if row["answer"] is not None:
                affected = json.loads(row["sources"]).get("affected", [])
                if affected:
                    for assignment in _affected(conn, row, people):
                        if assignment in affected:
                            recipients.setdefault(assignment[2], ("affected", None))
                recipients.pop(row["answered_by"], None)
                recipients[asker] = ("asker", None)
            for person, (scope, grant) in recipients.items():
                notices.send(
                    person,
                    "mentor_answer" if row["answer"] is not None else "mentor_question",
                    "info",
                    [row["id"], row["version"]],
                    grant=grant if scope == "team" else None,
                )
    notices.finish()


def _notify(conn, project, recipients, now):
    for member in sorted(set(recipients)):
        sync_publish.publish(
            conn,
            project,
            sync_publish.personal(member),
            "chat_changed",
            None,
            None,
            None,
            str(uuid4()),
            datetime.fromtimestamp(now, UTC).isoformat(),
        )


def submit(conn: Connection, project: str, actor: str, key: str, body, now: int) -> dict:
    member, role, epoch = governance_policy.identity(conn, project, actor)
    if role == "mentor":
        raise DomainError("mentor_request_forbidden", "Недоступно для этой роли.", 403)
    check_material([body.text, body.attempts, body.needed])
    task_id = str(body.task_id) if body.task_id else None
    task = _task(conn, project, task_id)
    request = body.model_dump(mode="json")
    # Keep the digest of pre-v44 requests, including their two optional null identifiers.
    for field in ("topic", "priority", "attempts", "needed"):
        if request[field] is None:
            del request[field]
    digest = hashlib.sha256(encode(request).encode()).hexdigest()
    current = conn.execute("PRAGMA user_version").fetchone()[0] >= 44
    owner = (project, member, epoch)
    prior = conn.execute(
        """SELECT id,question_digest FROM mentor_questions
           WHERE project_id=? AND asker_id=? AND asker_epoch=? AND question_key=?""",
        (*owner, key),
    ).fetchone()
    if current and not prior:
        prior = conn.execute(
            """SELECT question_id,digest FROM mentor_question_aliases
             WHERE project_id=? AND asker_id=? AND epoch=? AND request_key=?""",
            (*owner, key),
        ).fetchone()
    if prior:
        if prior[1] != digest:
            raise DomainError("idempotency_conflict", "Ключ связан с другим вопросом.")
        return _view(conn, _row(conn, project, prior[0]), "asker", now)
    requirement = str(body.requirement_id) if body.requirement_id else None
    topic = body.topic or mentor_documents.topic_for(body.text)
    versions, refs, document = mentor_documents.inspect_documents(conn, project, topic, requirement)
    if requirement and (not refs or (task and requirement not in task["requirement_ids"])):
        raise not_found("Требование")
    if body.attempts or body.needed or not current:
        # A concrete request for human help is not discharged by a citation.
        document = None
    routed = [] if document else _routing(conn, project, task, member, now)
    answer = None
    stored = refs
    if current:
        details = {
            "topic": topic,
            "priority": body.priority,
            "attempts": body.attempts,
            "needed": body.needed,
        }
        signature = hashlib.sha256(
            encode(
                [task_id, requirement, details, versions, " ".join(body.text.split()), routed]
            ).encode()
        ).hexdigest()
        # Do not let one participant discover or implicitly subscribe to another's exchange.
        duplicate = conn.execute(
            """SELECT id FROM mentor_questions WHERE project_id=? AND asker_id=? AND asker_epoch=?
               AND json_extract(sources,'$.signature')=? ORDER BY rowid DESC LIMIT 1""",
            (*owner, signature),
        ).fetchone()
        if duplicate:
            conn.execute(
                "INSERT INTO mentor_question_aliases VALUES (?,?,?,?,?,?)",
                (*owner, key, digest, duplicate[0]),
            )
            return _view(conn, _row(conn, project, duplicate[0]), "asker", now)
        stored = {
            "references": refs,
            "versions": versions,
            "signature": signature,
            "request": details,
        }
        if document:
            answer = document.pop("text")
            stored.update(document=document, answered_at=now)
    question = str(uuid4())
    conn.execute(
        """INSERT INTO mentor_questions
           (id,project_id,asker_id,asker_epoch,question_key,question_digest,task_id,
            text,sources,audience,created_at,answer) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            question,
            *owner,
            key,
            digest,
            task_id,
            body.text,
            encode(stored),
            encode(routed),
            now,
            answer,
        ),
    )
    _notify(conn, project, (row[0] for row in routed), now)
    refresh(conn, project, now)
    return _view(conn, _row(conn, project, question), "asker", now)


def _read(conn, project, actor, question, now):
    member, role, epoch = governance_policy.identity(conn, project, actor)
    row = _row(conn, project, question)
    access = _authorized(conn, row, member, role, epoch, now) if row is not None else None
    if access is None:
        raise not_found("Вопрос")
    return row, access, member


def read(conn: Connection, project: str, actor: str, question: str, now: int) -> dict:
    row, access, _ = _read(conn, project, actor, question, now)
    return _view(conn, row, access, now)


def listing(
    conn: Connection, project: str, actor: str, now: int, limit: int, offset: int
) -> list[dict]:
    member, role, epoch = governance_policy.identity(conn, project, actor)
    ids = conn.execute(
        """SELECT q.id FROM mentor_questions q WHERE q.project_id=? AND
           ((q.asker_id=? AND q.asker_epoch=?) OR EXISTS (
             SELECT 1 FROM json_each(q.audience) a
                WHERE json_extract(a.value,'$[0]')=? AND json_extract(a.value,'$[1]')=?))
           ORDER BY q.rowid DESC""",
        (project, member, epoch, member, epoch),
    )
    result = []
    for (identifier,) in ids:
        row = _row(conn, project, identifier)
        access = _authorized(conn, row, member, role, epoch, now)
        if access:
            if offset:
                offset -= 1
            else:
                result.append(_view(conn, row, access, now))
                if len(result) >= limit:
                    break
    return result


def reply(
    conn: Connection, project: str, actor: str, question: str, key: str, body, now: int
) -> dict:
    row, access, member = _read(conn, project, actor, question, now)
    if access != "receiver":
        raise DomainError("mentor_reply_forbidden", "Ответ доступен назначенному получателю.", 403)
    stored = json.loads(row["sources"])
    if row["answered_by"] == member and row["answer_key"] == key:
        if (stored.get("label") if isinstance(stored, dict) else None) != body.source_label:
            raise DomainError("idempotency_conflict", "Изменился источник ответа.")
        if (row["answer"], row["version"]) != (body.text, body.expected_version + 1):
            raise DomainError("idempotency_conflict", "Ключ связан с другим ответом.")
        return _view(conn, row, access, now)
    if row["version"] != body.expected_version or row["answer"] is not None:
        raise DomainError("version_conflict", "Вопрос изменился.")
    check_material([body.text, body.source_label])
    if not isinstance(stored, dict):
        stored = {
            "references": stored,
            "request": dict.fromkeys(("topic", "priority", "attempts", "needed")),
            "versions": {"case_version_id": None, "revision_id": None},
        }
    stored.update(
        label=body.source_label,
        answered_at=now,
        affected=_affected(conn, row, sync_publish.roster(conn, project)),
    )
    conn.execute(
        """UPDATE mentor_questions SET answer=?,answer_key=?,answered_by=?,
                version=version+1,sources=?
           WHERE id=?""",
        (body.text, key, member, encode(stored), question),
    )
    asker = conn.execute(
        """SELECT 1 FROM project_memberships m LEFT JOIN sync_membership_epochs e
              ON e.membership_id=m.id WHERE m.id=? AND m.state='active'
              AND coalesce(e.version,0)=?""",
        (row["asker_id"], row["asker_epoch"]),
    ).fetchone()
    if asker:
        _notify(conn, project, {row["asker_id"]}, now)
    refresh(conn, project, now)
    return _view(conn, _row(conn, project, question), access, now)
