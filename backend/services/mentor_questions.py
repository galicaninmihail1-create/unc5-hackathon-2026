"""Route explicit questions without giving recipients access to private histories."""

import hashlib
import json
from datetime import UTC, datetime
from sqlite3 import Row
from uuid import uuid4

from backend.ai.hako_context import check_material
from backend.database.store import encode
from backend.services import governance_policy, sync_publish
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
        elif authority.mode in {"solo", "teamlead"} and member == authority.leader:
            routed.append([member, epoch, "lead", None])
        elif task and task["assignee_membership_id"] == member:
            routed.append([member, epoch, "responsible", None])
    if not routed:
        raise DomainError("mentor_recipient_missing", "Назначьте ответственного за вопрос.")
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
            if governance_policy.read(conn, project, now).mode in {"solo", "teamlead"}:
                return "receiver"
        if scope in {"task", "responsible"}:
            try:
                task = _task(conn, project, row["task_id"])
            except DomainError:
                return None
            if scope == "task" and role == "mentor" and task["reviewer_membership_id"] == member:
                return "receiver"
            if scope == "responsible" and task["assignee_membership_id"] == member:
                return "receiver"
    return None


def _row(conn, project, question):
    cursor = conn.cursor()
    cursor.row_factory = Row
    return cursor.execute(
        "SELECT * FROM mentor_questions WHERE project_id=? AND id=?", (project, question)
    ).fetchone()


def _view(row, access):
    return {
        "question_id": row["id"],
        "version": row["version"],
        "task_id": row["task_id"],
        "text": row["text"],
        "answer": row["answer"],
        "source_refs": json.loads(row["sources"]),
        "status": "answered" if row["answer"] is not None else "routed",
        "allowed_actions": ["reply"] if access == "receiver" and row["answer"] is None else [],
    }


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


def submit(conn, project, actor, key, body, now):
    member, role, epoch = governance_policy.identity(conn, project, actor)
    if role == "mentor":
        raise DomainError("mentor_request_forbidden", "Недоступно для этой роли.", 403)
    check_material(body.text)
    task_id = str(body.task_id) if body.task_id else None
    task = _task(conn, project, task_id)
    digest = hashlib.sha256(encode(body.model_dump(mode="json")).encode()).hexdigest()
    prior = conn.execute(
        """SELECT id,question_digest FROM mentor_questions
           WHERE project_id=? AND asker_id=? AND asker_epoch=? AND question_key=?""",
        (project, member, epoch, key),
    ).fetchone()
    if prior:
        if prior[1] != digest:
            raise DomainError("idempotency_conflict", "Ключ связан с другим вопросом.")
        return _view(_row(conn, project, prior[0]), "asker")
    sources = []
    if body.requirement_id:
        requirement = str(body.requirement_id)
        scope = conn.execute(
            """SELECT id,items FROM requirement_revisions WHERE project_id=? AND kind='approved'
               ORDER BY draft_version DESC LIMIT 1""",
            (project,),
        ).fetchone()
        if scope is None or not any(item["id"] == requirement for item in json.loads(scope[1])):
            raise not_found("Требование")
        # A task-scoped recipient sees only document references linked to that task.
        if task is None or requirement in task["requirement_ids"]:
            sources = [{"requirement_id": requirement, "revision_id": scope[0]}]
        else:
            raise not_found("Требование задачи")
    routed = _routing(conn, project, task, member, now)
    question = str(uuid4())
    conn.execute(
        """INSERT INTO mentor_questions
           (id,project_id,asker_id,asker_epoch,question_key,question_digest,task_id,
            text,sources,audience,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (
            question,
            project,
            member,
            epoch,
            key,
            digest,
            task_id,
            body.text,
            encode(sources),
            encode(routed),
            now,
        ),
    )
    _notify(conn, project, (row[0] for row in routed), now)
    return _view(_row(conn, project, question), "asker")


def _read(conn, project, actor, question, now):
    member, role, epoch = governance_policy.identity(conn, project, actor)
    row = _row(conn, project, question)
    access = _authorized(conn, row, member, role, epoch, now) if row is not None else None
    if access is None:
        raise not_found("Вопрос")
    return row, access, member


def read(conn, project, actor, question, now):
    row, access, _ = _read(conn, project, actor, question, now)
    return _view(row, access)


def listing(conn, project, actor, now, limit, offset):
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
                result.append(_view(row, access))
                if len(result) >= limit:
                    break
    return result


def reply(conn, project, actor, question, key, body, now):
    row, access, member = _read(conn, project, actor, question, now)
    if access != "receiver":
        raise DomainError("mentor_reply_forbidden", "Ответ доступен назначенному получателю.", 403)
    if row["answered_by"] == member and row["answer_key"] == key:
        if (row["answer"], row["version"]) != (body.text, body.expected_version + 1):
            raise DomainError("idempotency_conflict", "Ключ связан с другим ответом.")
        return _view(row, access)
    if row["version"] != body.expected_version or row["answer"] is not None:
        raise DomainError("version_conflict", "Вопрос изменился.")
    check_material(body.text)
    conn.execute(
        """UPDATE mentor_questions SET answer=?,answer_key=?,answered_by=?,version=version+1
           WHERE id=?""",
        (body.text, key, member, question),
    )
    asker = conn.execute(
        """SELECT 1 FROM project_memberships m LEFT JOIN sync_membership_epochs e
              ON e.membership_id=m.id WHERE m.id=? AND m.state='active'
              AND coalesce(e.version,0)=?""",
        (row["asker_id"], row["asker_epoch"]),
    ).fetchone()
    if asker:
        _notify(conn, project, {row["asker_id"]}, now)
    return _view(_row(conn, project, question), access)
