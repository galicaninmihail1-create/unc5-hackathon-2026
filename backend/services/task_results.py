"""Result revision and review rules shared by task commands and result reads."""

import json
from hashlib import sha256
from sqlite3 import Connection
from uuid import NAMESPACE_URL, uuid4, uuid5

from backend.api.result_models import EvidenceWrite, ResultWrite, ReviewWrite
from backend.database.store import encode
from backend.services.errors import DomainError, not_found

RESULT_ACTIONS = ("submit_for_review", "request_changes", "complete", "reopen")
RESULT_STATES = {
    "submit_for_review": "in_progress",
    "request_changes": "review",
    "complete": "review",
    "reopen": "done",
}
RESULT_ERRORS = {
    "result_required": "Укажите текущую редакцию результата и её версию.",
    "result_version_conflict": "Обновите редакцию результата.",
    "result_context_stale": "Основания проверки изменились.",
    "independent_review_required": "Назначьте независимого проверяющего в рабочем плане.",
    "criterion_not_confirmed": "Подтвердите каждый обязательный критерий.",
    "criterion_evidence_required": "Приложите пригодный материал по каждому указанному критерию.",
    "critical_review_required": "Завершите критическую проверку текущей редакции.",
    "milestone_review_required": "Подтвердите результат вместе с его контрольной точкой.",
    "review_reason_required": "Укажите решение по критерию или причину возврата либо переоткрытия.",
}
FILE_LIMIT = 2 * 1024 * 1024
PROJECT_FILE_LIMIT = 20 * 1024 * 1024
EVIDENCE_LIMIT = 50
FILE_COUNT = 10
REVIEW_LIMIT = 240


def criteria(task: dict) -> list[dict]:
    return [
        {
            "id": str(
                uuid5(NAMESPACE_URL, f"hakai/{task['plan_id']}/{task['id']}/criterion/{index}")
            ),
            "text": text,
            "basis_id": task["plan_id"],
        }
        for index, text in enumerate(task["acceptance_criteria"])
    ]


def executor_ids(task: dict) -> set[str]:
    return {
        task["assignee_membership_id"],
        task.get("original_assignee_membership_id"),
        *task["additional_assignee_membership_ids"],
        *task["ended_additional_assignee_membership_ids"],
    }


def independent_reviewer(task: dict, member: str, revision: dict | None) -> bool:
    return (
        task["reviewer_membership_id"] == member
        and member not in executor_ids(task)
        and member not in task.get("result_contributors", set())
        and (not revision or revision["author_membership_id"] != member)
    )


def approved_solo(task: dict) -> bool:
    return (
        not task.get("reviewer_unavailable")
        and task.get("approved_team_size") == 1
        and task["team_size_for_review"] == 1
        and task["confirmation_policy"] == "evidence"
        and bool(task["review_limitation"])
        and not task["reviewer_membership_id"]
        and not task["additional_assignee_membership_ids"]
        and not task["ended_additional_assignee_membership_ids"]
    )


def allowed(task: dict, member: str, role: str, action: str) -> bool:
    policy = task["confirmation_policy"]
    revision = task.get("current_result")
    assigned = role in {"member", "teamlead"} and (
        member == task["assignee_membership_id"]
        or member in task["additional_assignee_membership_ids"]
    )
    reviewer = independent_reviewer(task, member, revision)
    if action in {"create_result", "submit_for_review"}:
        return assigned or role == "teamlead"
    if action == "request_changes" and (
        revision
        and completion_context_denial(task, revision)
        and (assigned or role == "teamlead" or reviewer)
    ):
        return True
    if action == "add_evidence":
        return assigned or role == "teamlead" or reviewer
    if task.get("reviewer_unavailable") and action != "reopen":
        return False
    if (
        action == "complete"
        and role == "teamlead"
        and (
            policy == "milestone"
            or (not task["reviewer_membership_id"] and task["priority"] in {"critical", "high"})
        )
    ):
        return True
    if action == "reopen":
        return role == "teamlead" or reviewer or (policy == "self" and assigned)
    if (
        policy == "reviewer"
        or task["priority"] in {"critical", "high"}
        or task["reviewer_membership_id"]
    ):
        return reviewer or (role == "teamlead" and assigned and approved_solo(task))
    if policy == "self":
        return assigned
    # Evidence and criteria require a human decision. With no named reviewer,
    # use a separate active lead when possible, and allow documented solo evidence.
    contributor = member in executor_ids(task) or (
        revision and member == revision["author_membership_id"]
    )
    return (role == "teamlead" and not contributor) or (
        assigned and task["team_size_for_review"] == 1
    )


def rows(conn: Connection, sql: str, args: tuple) -> list[dict]:
    cursor = conn.execute(sql, args)
    columns = [column[0] for column in cursor.description]
    return [dict(zip(columns, row, strict=True)) for row in cursor]


def revision_for(conn: Connection, project: str, revision_id: str) -> dict:
    match = rows(
        conn,
        "SELECT * FROM task_result_revisions WHERE project_id=? AND id=?",
        (project, revision_id),
    )
    if not match:
        raise not_found("Редакция результата")
    return match[0]


def latest_revisions(conn: Connection, project: str) -> dict[str, dict]:
    return {
        item["task_id"]: item
        for item in rows(
            conn,
            """SELECT r.id,r.task_id,r.version,r.author_membership_id,r.submitted_at,
                      r.submitted_context,r.completed_at,r.closed_at,r.draft_context,
                      json_extract(r.report,'$.claimed_criterion_ids') AS claimed,
                      (SELECT COUNT(DISTINCT criterion_id) FROM task_criterion_reviews v
                       WHERE v.revision_id=r.id AND v.rowid IN
                         (SELECT MAX(last.rowid) FROM task_criterion_reviews last
                          WHERE last.revision_id=r.id
                          AND json_extract(last.decision,'$.decision') <> 'suggestion'
                          GROUP BY last.criterion_id)
                       AND json_extract(v.decision,'$.decision')='confirmed') AS confirmed
               FROM task_result_revisions r WHERE r.project_id=? AND r.version=(
                   SELECT MAX(v.version) FROM task_result_revisions v WHERE v.task_id=r.task_id
               )""",
            (project,),
        )
    }


def context_fingerprint(task: dict, parents: list[tuple], requirement_basis: list) -> str:
    fields = (
        task["plan_id"],
        task["id"],
        task["assignment_version"],
        task["assignee_membership_id"],
        sorted(task["additional_assignee_membership_ids"]),
        task["reviewer_membership_id"],
        requirement_basis,
        parents,
    )
    if revision := task.get("reviewer_revision"):
        fields += (revision,)
    return sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()


def summary(task: dict, revision: dict, confirmed: int) -> dict:
    current = bool(
        not revision["closed_at"]
        and revision["submitted_context"] == task["result_context"]
        and not task["execution"]["blockers"]
        and (not revision["completed_at"] or task["execution"]["work_status"] == "done")
    )
    return {
        "id": revision["id"],
        "version": revision["version"],
        "state": (
            "closed"
            if revision["closed_at"]
            else "completed"
            if revision["completed_at"]
            else "submitted"
            if revision["submitted_at"]
            else "draft"
        ),
        "historically_confirmed": bool(revision["completed_at"]),
        "confirmation_current": current and bool(revision["completed_at"]),
        "needs_review": bool(revision["submitted_at"] and not current),
        "confirmed_criterion_count": confirmed,
        "required_criterion_count": len(task["acceptance_criteria"]),
    }


def result_detail(task: dict, revision: dict, confirmed: int) -> dict:
    return (
        summary(task, revision, confirmed)
        | {
            key: revision[key]
            for key in (
                "project_id",
                "task_id",
                "author_id",
                "author_membership_id",
                "created_at",
                "submitted_at",
                "completed_at",
                "closed_at",
            )
        }
        | {"report": json.loads(revision["report"]), "basis": json.loads(revision["basis"])}
    )


def check_criteria(task: dict, ids: list[str]) -> None:
    if len(set(ids)) != len(ids) or set(ids) - {item["id"] for item in task["criteria"]}:
        raise DomainError("invalid_criterion", "Укажите уникальные критерии этой задачи.", 422)


def create_revision(
    conn: Connection,
    task: dict,
    member: str,
    actor: str,
    at: str,
    body: ResultWrite,
) -> str:
    if task["execution"]["work_status"] != "in_progress":
        raise DomainError("invalid_transition", "Черновик доступен для задачи в работе.")
    report = body.model_dump(mode="json", exclude={"expected_version"}, exclude_none=True)
    check_criteria(task, report["claimed_criterion_ids"])
    revision = task["current_result"]
    if revision and not revision["closed_at"]:
        close_revision(conn, revision["id"], at)
    id_ = str(uuid4())
    conn.execute(
        """INSERT INTO task_result_revisions
           (id,project_id,plan_id,task_id,version,author_id,author_membership_id,created_at,
            report,basis,draft_context) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (
            id_,
            task["project_id"],
            task["plan_id"],
            task["id"],
            revision["version"] + 1 if revision else 1,
            actor,
            member,
            at,
            encode(report),
            encode(task["result_basis"]),
            task["result_context"],
        ),
    )
    return id_


def close_revision(conn: Connection, revision: str, at: str) -> None:
    conn.execute("UPDATE task_result_revisions SET closed_at=? WHERE id=?", (at, revision))


def require_current(task: dict, revision: dict) -> None:
    if revision["task_id"] != task["id"]:
        raise not_found("Редакция результата")
    if task["current_result"]["id"] != revision["id"] or revision["closed_at"]:
        raise DomainError("result_version_conflict", RESULT_ERRORS["result_version_conflict"])


def add_evidence(
    conn: Connection,
    task: dict,
    revision: dict,
    actor: str,
    member: str,
    role: str,
    at: str,
    body: EvidenceWrite,
    file: tuple[dict, bytes] | None,
) -> str:
    require_current(task, revision)
    check_criteria(task, [str(body.criterion_id)])
    state = task["execution"]["work_status"]
    if state not in {"in_progress", "review"}:
        raise DomainError("invalid_transition", "Редакция закрыта для этих материалов.")
    if body.source == "human_check" and state != "review":
        raise DomainError(
            "human_check_requires_reviewer", "Свидетельство проверки добавляет проверяющий.", 403
        )
    if state == "review" and not allowed(task, member, role, "record_review"):
        raise DomainError("forbidden", "Материалы проверки добавляет проверяющий.", 403)
    if state == "review" and file is None and body.source != "human_check":
        raise DomainError("invalid_transition", "Редакция закрыта для этих материалов.")
    if body.kind == "file" and file is None:
        raise DomainError("attachment_required", "Используйте загрузку файла.", 422)
    count, file_count = conn.execute(
        """SELECT count(*), count(content) FROM task_result_evidence WHERE revision_id=?""",
        (revision["id"],),
    ).fetchone()
    if count >= EVIDENCE_LIMIT or (file and file_count >= FILE_COUNT):
        raise DomainError("evidence_limit", "Достигнут лимит материалов редакции.", 413)
    material = body.model_dump(mode="json", exclude={"expected_version", "criterion_id"})
    content = None
    if file:
        metadata, content = file
        used = conn.execute(
            "SELECT coalesce(sum(length(content)),0) FROM task_result_evidence WHERE project_id=?",
            (task["project_id"],),
        ).fetchone()[0]
        if used + len(content) > PROJECT_FILE_LIMIT:
            raise DomainError("attachment_quota", "Достигнут лимит хранения проекта.", 413)
        material.update(metadata)
    evidence_id = str(uuid4())
    conn.execute(
        """INSERT INTO task_result_evidence
           (id,project_id,revision_id,criterion_id,author_id,created_at,material,content)
           VALUES (?,?,?,?,?,?,?,?)""",
        (
            evidence_id,
            task["project_id"],
            revision["id"],
            str(body.criterion_id),
            actor,
            at,
            encode(material),
            content,
        ),
    )
    return evidence_id


def evidence_rows(conn: Connection, revision: str, limit: int = 50, offset: int = 0) -> list[dict]:
    return rows(
        conn,
        """SELECT id,project_id,revision_id,criterion_id,author_id,created_at,material
                 FROM task_result_evidence WHERE revision_id=? ORDER BY rowid LIMIT ? OFFSET ?""",
        (revision, limit, offset),
    )


def review_rows(conn: Connection, revision: str) -> list[dict]:
    return rows(
        conn,
        """SELECT * FROM task_criterion_reviews WHERE revision_id=? ORDER BY rowid""",
        (revision,),
    )


def evidence_usable(material: dict) -> bool:
    return (
        material["source"] not in {"external_ai", "external_reference"}
        and not material["url"]
        and bool(material.get("text") or material.get("sha256"))
    )


def criterion_context(conn: Connection, task: dict, revision: str, criterion: str) -> str:
    evidence_ids = [
        id_
        for (id_,) in conn.execute(
            """SELECT id FROM task_result_evidence WHERE revision_id=? AND criterion_id=?
               ORDER BY rowid""",
            (revision, criterion),
        )
    ]
    return sha256(encode([task["result_context"], evidence_ids]).encode()).hexdigest()


def review_context_current(conn: Connection, task: dict, review: dict) -> bool:
    current = criterion_context(conn, task, review["revision_id"], review["criterion_id"])
    if review["context"] == current:
        return True
    # v11 saved the task context alone. Preserve legacy reviews when their
    # criterion evidence has remained unchanged since the decision.
    return (
        review["context"] == task["result_context"]
        and not conn.execute(
            """SELECT 1 FROM task_result_evidence WHERE revision_id=? AND criterion_id=?
           AND created_at>? LIMIT 1""",
            (review["revision_id"], review["criterion_id"], review["created_at"]),
        ).fetchone()
    )


def record_review(
    conn: Connection,
    task: dict,
    revision: dict,
    actor: str,
    member: str,
    at: str,
    body: ReviewWrite,
) -> str:
    require_current(task, revision)
    check_criteria(task, [str(body.criterion_id)])
    if task["execution"]["work_status"] != "review" or not revision["submitted_at"]:
        raise DomainError("invalid_transition", "Редакция не находится на проверке.")
    if body.decision == "confirmed" and completion_context_denial(task, revision):
        raise DomainError("result_context_stale", RESULT_ERRORS["result_context_stale"])
    decision = body.model_dump(mode="json", exclude={"expected_version", "criterion_id"})
    supplied = set(decision["evidence_ids"])
    materials = {
        row["id"]: json.loads(row["material"])
        for row in evidence_rows(conn, revision["id"])
        if row["criterion_id"] == str(body.criterion_id)
    }
    if len(supplied) != len(decision["evidence_ids"]) or supplied - materials.keys():
        raise DomainError("invalid_evidence", "Выберите материалы этого критерия и редакции.", 422)
    if body.decision == "confirmed" and needs_evidence(task):
        if not any(evidence_usable(materials[item]) for item in supplied):
            raise DomainError(
                "criterion_evidence_required", RESULT_ERRORS["criterion_evidence_required"]
            )
        if member in executor_ids(task) or member == revision["author_membership_id"]:
            if not body.limitations:
                raise DomainError(
                    "review_limitation_required", "Укажите ограничение независимости.", 422
                )
    if body.decision == "confirmed" and body.verification_kind == "documented_check":
        if not any(
            evidence_usable(materials[item])
            and (
                materials[item]["kind"] == "check_log" or materials[item]["source"] == "human_check"
            )
            for item in supplied
        ):
            raise DomainError(
                "documented_check_required", "Приложите лог или свидетельство проверки.", 422
            )
    count = conn.execute(
        "SELECT count(*) FROM task_criterion_reviews WHERE revision_id=?", (revision["id"],)
    ).fetchone()[0]
    if count >= REVIEW_LIMIT:
        raise DomainError("review_limit", "Достигнут лимит решений редакции.", 409)
    review_id = str(uuid4())
    conn.execute(
        """INSERT INTO task_criterion_reviews
           (id,project_id,revision_id,criterion_id,reviewer_id,reviewer_membership_id,
            created_at,decision,context) VALUES (?,?,?,?,?,?,?,?,?)""",
        (
            review_id,
            task["project_id"],
            revision["id"],
            str(body.criterion_id),
            actor,
            member,
            at,
            encode(decision),
            criterion_context(conn, task, revision["id"], str(body.criterion_id)),
        ),
    )
    return review_id


def effective_reviews(reviews: list[dict]) -> dict[str, dict]:
    return {
        review["criterion_id"]: review | json.loads(review["decision"])
        for review in reviews
        if json.loads(review["decision"])["decision"] != "suggestion"
    }


def needs_evidence(task: dict) -> bool:
    return task["confirmation_policy"] != "self" or task["priority"] in {"high", "critical"}


def draft_is_supported(conn: Connection, task: dict, revision: dict) -> bool:
    if not needs_evidence(task):
        return True
    claimed = set(json.loads(revision["claimed"]))
    eligible = {
        row["criterion_id"]
        for row in evidence_rows(conn, revision["id"])
        if evidence_usable(json.loads(row["material"]))
    }
    return bool(claimed and claimed <= eligible)


def completion_context_denial(task: dict, revision: dict) -> bool:
    return bool(
        task["execution"]["blockers"] or revision["submitted_context"] != task["result_context"]
    )


def result_denial(task: dict, action: str) -> str | None:
    state = task["execution"]["work_status"]
    if state != RESULT_STATES[action]:
        return "invalid_transition"
    current = task["current_result"]
    if not current or current["closed_at"]:
        return "result_required"
    if action == "submit_for_review":
        if task["execution"]["blockers"]:
            return "task_blocked"
        if current["draft_context"] != task["result_context"]:
            return "result_context_stale"
        if not current["supported"]:
            return "criterion_evidence_required"
    if action == "complete":
        if task["confirmation_policy"] == "milestone":
            return "milestone_review_required"
        if (
            task["priority"] == "high"
            and not task["reviewer_membership_id"]
            and not approved_solo(task)
        ):
            return "independent_review_required"
        if completion_context_denial(task, current):
            return "result_context_stale"
        if current["confirmed"] != len(task["criteria"]):
            return "criterion_not_confirmed"
    return None


def apply_result_transition(
    conn: Connection,
    task: dict,
    record: dict,
    command,
    at: str,
) -> tuple[list[dict], str | None]:
    action, reason = command.action, command.reason
    if command.result_id is None or command.result_version is None:
        raise DomainError("result_required", RESULT_ERRORS["result_required"], 422)
    revision = revision_for(conn, task["project_id"], str(command.result_id))
    require_current(task, revision)
    if revision["version"] != command.result_version:
        raise DomainError("result_version_conflict", RESULT_ERRORS["result_version_conflict"])
    revision_id = revision["id"]
    links = [{"kind": "result", "id": revision_id}]
    if action == "submit_for_review":
        conn.execute(
            "UPDATE task_result_revisions SET submitted_at=?,submitted_context=? WHERE id=?",
            (at, task["result_context"], revision_id),
        )
        record["status"] = "review"
    elif action == "complete":
        complete_result(conn, task, record, revision, at)
    else:
        if action == "request_changes":
            decisions = effective_reviews(review_rows(conn, revision_id))
            negative = next(
                (
                    review
                    for review in decisions.values()
                    if command.review_id
                    and review["id"] == str(command.review_id)
                    and review["decision"] in {"rejected", "changes_required"}
                ),
                None,
            )
            stale_return = (
                not command.review_id and bool(reason) and completion_context_denial(task, revision)
            )
            if negative is None and not stale_return:
                raise DomainError(
                    "review_reason_required", RESULT_ERRORS["review_reason_required"], 422
                )
            if negative:
                links.append({"kind": "review", "id": negative["id"]})
                reason = reason or negative["reason"]
        elif not command.reason:
            raise DomainError(
                "review_reason_required", RESULT_ERRORS["review_reason_required"], 422
            )
        close_revision(conn, revision_id, at)
        record["status"] = "in_progress"
    return links, reason


def complete_result(
    conn: Connection,
    task: dict,
    record: dict,
    revision: dict,
    at: str,
) -> None:
    decisions = effective_reviews(review_rows(conn, revision["id"]))
    for criterion in task["criteria"]:
        review = decisions.get(criterion["id"])
        if not review or not current_positive(conn, task, review):
            raise DomainError("criterion_not_confirmed", RESULT_ERRORS["criterion_not_confirmed"])
    conn.execute("UPDATE task_result_revisions SET completed_at=? WHERE id=?", (at, revision["id"]))
    record["status"] = "done"


def current_positive(conn: Connection, task: dict, review: dict) -> bool:
    if review["decision"] != "confirmed" or not review_context_current(conn, task, review):
        return False
    row = conn.execute(
        "SELECT role FROM project_memberships WHERE id=? AND project_id=? AND state='active'",
        (review["reviewer_membership_id"], task["project_id"]),
    ).fetchone()
    return bool(row and allowed(task, review["reviewer_membership_id"], row[0], "record_review"))


def detail_with_reviews(conn: Connection, task: dict, revision: dict) -> dict:
    effective = effective_reviews(review_rows(conn, revision["id"]))
    count = sum(review["decision"] == "confirmed" for review in effective.values())
    return result_detail(task, revision, count)


def review_views(
    conn: Connection,
    task: dict,
    revision: dict,
    limit: int,
    offset: int,
) -> list[dict]:
    latest = effective_reviews(review_rows(conn, revision["id"]))
    page = rows(
        conn,
        """SELECT * FROM task_criterion_reviews WHERE revision_id=?
                 ORDER BY rowid DESC LIMIT ? OFFSET ?""",
        (revision["id"], limit, offset),
    )
    valid_context = not revision["closed_at"] and not completion_context_denial(task, revision)
    results = []
    for row in page:
        row = row | json.loads(row["decision"])
        effective = latest.get(row["criterion_id"], {})
        current = bool(
            valid_context
            and effective.get("id") == row["id"]
            and review_context_current(conn, task, row)
        )
        results.append(
            {key: value for key, value in row.items() if key != "context"}
            | {
                "task_id": task["id"],
                "basis_id": task["plan_id"],
                "result_version": revision["version"],
                "current": current,
            }
        )
    return results


def evidence_views(
    conn: Connection,
    task: dict,
    revision: dict,
    limit: int,
    offset: int,
) -> list[dict]:
    decisions = effective_reviews(review_rows(conn, revision["id"]))
    reviewed = {
        id_: (
            "documented_check"
            if review.get("verification_kind") == "documented_check"
            else "human_checked"
        )
        for review in decisions.values()
        if review["decision"] == "confirmed"
        for id_ in review["evidence_ids"]
    }
    output = []
    for row in evidence_rows(conn, revision["id"], limit, offset):
        material = json.loads(row.pop("material"))
        state = "claimed"
        if row["id"] in reviewed:
            state = reviewed[row["id"]]
        elif evidence_usable(material):
            state = "needs_review" if revision["submitted_at"] else "viewable"
        output.append(row | material | {"task_id": task["id"], "state": state})
    return output
