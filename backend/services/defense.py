"""Project defense projections derived from current, permitted verification evidence."""

import hashlib
import json
from datetime import datetime
from time import time
from uuid import uuid4

from backend.ai.hako_context import check_material, select_fields
from backend.database.defense import project_completed
from backend.database.planning import basis, plan_version
from backend.database.store import encode
from backend.services import (
    defense_audit,
    defense_material,
    governance_policy,
    outcome_events,
    task_results,
)
from backend.services.errors import DomainError, not_found
from backend.services.launch import event_data
from backend.services.verification import latest_decisions, requirement_states, verification_context


def _digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def _actor(conn, project, actor, now):
    member, role, epoch = governance_policy.identity(conn, project, actor)
    if role == "mentor" and not governance_policy.team_mentor(conn, project, member, epoch, now):
        raise not_found("Подготовка к защите")
    return member, role, epoch


def _projection(conn, project, work=None):
    plan = plan_version(conn, project, state="approved")
    revision, requirements, tasks = (
        work if work is not None else verification_context(conn, project)
    )
    states = requirement_states(conn, requirements, tasks, latest_decisions(conn, project))
    items = [
        select_fields(row, ("requirement_id", "description", "mandatory", "state", "decision_id"))
        for row in states.values()
    ]
    verified_tasks = []
    for task in tasks.values():
        result = task.get("result")
        if not result or not result["confirmation_current"]:
            continue
        reviews = task_results.effective_reviews(task_results.review_rows(conn, result["id"]))
        if not all(
            (review := reviews.get(criterion["id"]))
            and task_results.current_positive(conn, task, review)
            for criterion in task["criteria"]
        ):
            continue
        verified_tasks.append(
            {
                "task_id": task["id"],
                "title": task["title"],
                "result_id": result["id"],
                "result_version": result["version"],
            }
        )
    mandatory = [row for row in items if row["mandatory"]]
    confirmed = bool(
        plan
        and plan["basis"] == basis(conn, project)
        and mandatory
        and all(row["state"] == "confirmed" for row in mandatory)
    )
    snapshot = {
        "plan_id": plan["id"] if plan else None,
        "requirements_revision_id": revision,
        "defense_at": event_data(conn, project).get("defense_at"),
        "confirmed_readiness": "confirmed" if confirmed else "unconfirmed",
        "requirements": items,
        "results": verified_tasks,
    }
    changed_calendar = conn.execute(
        """SELECT t.id, json_extract(t.data,'$.planned_start'),
                  json_extract(t.data,'$.planned_end'), json_extract(t.data,'$.deadline')
           FROM plan_tasks pt JOIN tasks t ON t.id=pt.task_id
           WHERE pt.project_id=? AND EXISTS(
               SELECT 1 FROM json_each(t.data,'$.history')
               WHERE json_extract(value,'$.kind')='calendar_replanned')
           ORDER BY t.id""",
        (project,),
    ).fetchall()
    if changed_calendar:
        snapshot["changed_calendar"] = [list(row) for row in changed_calendar]
    # Separate evidence from human reports so a statement can never certify itself.
    evidence = _digest([snapshot, sorted((t["id"], t["version"]) for t in tasks.values())])
    claim = outcome_events.claim(conn, project, evidence)
    delivery = conn.execute(
        """SELECT id FROM defense_records WHERE project_id=? AND kind='submission'
           ORDER BY rowid DESC LIMIT 1""",
        (project,),
    ).fetchone()
    return snapshot | {
        "basis": _digest([evidence, claim, delivery[0] if delivery else None]),
        "readiness_claim": claim,
        "evidence_basis": evidence,
    }


def read(conn, project, actor, now):
    member, role, _ = _actor(conn, project, actor, now)
    data = _current(conn, project)
    if project_completed(conn, project):
        from backend.services import epilogue

        closed = epilogue.current(conn, project)
        data.update(
            select_fields(
                closed,
                (
                    "actual_result",
                    "defense",
                    "confirmed_readiness",
                    "plan_id",
                    "results",
                    "requirements",
                    "submission",
                    "readiness_claim",
                ),
            )
        )
    actions = []
    if role != "mentor" and data["plan_id"]:
        from backend.database.defense import project_archived

        state = governance_policy.read(conn, project, now)
        if not project_completed(conn, project):
            actions.extend(["practice", "package"])
        if not project_archived(conn, project) and (
            state.leader == member or governance_policy.requires_collective(state, "submit_project")
        ):
            if not project_completed(conn, project):
                actions.extend(["declare_readiness", "submit_project", "finalize_project"])
            if data["defense"] == "not_recorded":
                actions.append("record_defense")
            if not data["actual_result"]:
                actions.append("record_result")
    data["allowed_actions"] = actions
    return select_fields(
        data,
        (
            "readiness_claim",
            "defense",
            "actual_result",
            "allowed_actions",
            "plan_id",
            "requirements_revision_id",
            "defense_at",
            "basis",
            "confirmed_readiness",
            "requirements",
            "results",
            "submission",
        ),
    )


def _current(conn, project):
    snapshot = _projection(conn, project)
    row = conn.execute(
        """SELECT id,created_at,snapshot FROM defense_records
           WHERE project_id=? AND kind='submission' ORDER BY rowid DESC LIMIT 1""",
        (project,),
    ).fetchone()
    delivery = None
    if row:
        saved = json.loads(row[2])
        delivery = {
            "submission_id": row[0],
            "submitted_at": saved.get("submitted_at") or row[1],
            "recorded_at": row[1],
            "status": "confirmed_by_user",
        } | select_fields(saved, ("confirmed_readiness", "claimed_readiness", "notes", "materials"))
    return snapshot | {"submission": delivery} | outcome_events.recorded(conn, project)


def audit(conn, project, actor, now):
    _actor(conn, project, actor, now)
    work = verification_context(conn, project)
    readiness = _projection(conn, project, work)
    event = event_data(conn, project)
    blockers = [
        {"task_id": task["id"], "task_version": task["version"]}
        for task in work[2].values()
        if task["priority"] == "critical"
        and task["status"] not in {"done", "canceled"}
        and task["execution"]["blockers"]
    ]
    missing = [
        item["requirement_id"]
        for item in readiness["requirements"]
        if item["mandatory"] and item["state"] != "confirmed"
    ]
    checks = []
    if not readiness["plan_id"]:
        checks.append("confirm_plan")
    if blockers:
        checks.append("resolve_critical_blockers")
    if missing:
        checks.append("collect_mandatory_evidence")
    if not readiness["results"]:
        checks.append("reproduce_demo_and_attach_evidence")
    if readiness["confirmed_readiness"] == "unconfirmed" and not checks:
        checks.append("check_current_plan_and_requirements")

    def deadline(value):
        return {
            "at": value,
            "seconds_remaining": max(0, int(datetime.fromisoformat(value).timestamp() - now))
            if value
            else None,
        }

    evidence = defense_audit.review(conn, project, work[2], event, now)
    open_work = any(
        evidence[field]
        for field in (
            "open_critical_task_ids",
            "unassigned_task_ids",
            "resource_blocked_task_ids",
            "missing_integration_milestone_ids",
        )
    )
    snapshot = {k: v for k, v in evidence.items() if k != "remaining_reserve_minutes"}
    snapshot["event_version"] = conn.execute(
        "SELECT json_extract(data,'$.event_version') FROM projects WHERE id=?", (project,)
    ).fetchone()[0]
    submission = event.get("submission_deadline")
    defense = event.get("defense_at")
    completed = project_completed(conn, project)
    return {
        "basis": _digest(
            [readiness["basis"], submission, defense, blockers, checks, completed, snapshot]
        ),
        "evidence": evidence,
        "submission": deadline(submission),
        "defense": deadline(defense),
        "confirmed_readiness": readiness["confirmed_readiness"],
        "critical_blockers": blockers,
        "unconfirmed_mandatory_requirements": missing,
        "checks": checks,
        "suggested_priority": (
            "none"
            if completed
            else ("stabilize_demo" if checks or open_work else "offer_voluntary_practice")
        ),
    }


def preparation_package(conn, project, actor, scope, now):
    member, role, epoch = _actor(conn, project, actor, now)
    if scope == "private" and role == "mentor":
        raise not_found("Личный пакет защиты")
    work = verification_context(conn, project)
    readiness = _projection(conn, project, work)
    if readiness["plan_id"] is None:
        raise DomainError("plan_required", "Утвердите рабочий план проекта.")
    tasks = work[2].values()
    if scope == "private":
        tasks = [
            task
            for task in tasks
            if member == task["assignee_membership_id"]
            or member in task["additional_assignee_membership_ids"]
            or (task["current_result"] or {}).get("author_membership_id") == member
        ]
    relevant = {task["id"] for task in tasks}
    requirements = {row["id"] for task in tasks for row in task["result_requirement_basis"]}
    selected = {
        "requirements": [
            item
            for item in readiness["requirements"]
            if scope == "team" or item["requirement_id"] in requirements
        ],
        "results": [item for item in readiness["results"] if item["task_id"] in relevant],
    }
    package = {
        "scope": scope,
        "plan_id": readiness["plan_id"],
        "requirements_revision_id": readiness["requirements_revision_id"],
        "submission_deadline": event_data(conn, project).get("submission_deadline"),
        "defense_at": readiness["defense_at"],
        "confirmed_readiness": readiness["confirmed_readiness"],
        "tasks": [
            select_fields(item, ("id", "title", "expected_result", "status", "version"))
            for item in tasks
        ],
        **selected,
    }
    from backend.services import defense_format

    package["presentation"] = defense_format.current(conn, project)
    if scope == "private" and package["presentation"]["status"] == "agreed":
        package["speaker"] = member in package["presentation"]["speaker_ids"]
    package["brief"] = defense_material.briefing(
        conn, project, selected, tasks, member if scope == "private" else None
    )
    package["practice_prompts"] = defense_material.prompts(package, package["brief"])
    check_material(package)
    return package | {"basis": _digest([[member, epoch, role], package])}


def submit(conn, project, actor, key, body):
    now = int(time())
    member, _, epoch = governance_policy.identity(conn, project, actor)
    snapshot = _projection(conn, project)
    if (
        snapshot["plan_id"] != str(body.expected_plan_id)
        or snapshot["requirements_revision_id"] != str(body.expected_requirements_revision_id)
        or snapshot["basis"] != body.expected_basis
    ):
        raise DomainError("version_conflict", "Основания сдачи проекта изменились.")
    check_material(body.notes)
    record = str(uuid4())
    if body.submitted_at is not None and body.submitted_at.timestamp() > now:
        raise DomainError("invalid_submission_time", "Сдача ещё не состоялась.", 422)
    if project_completed(conn, project):
        raise DomainError("project_completed", "Подготовка завершена.")
    outcome_events.validate_materials(conn, project, body.model_dump(mode="json"))
    snapshot.update(
        select_fields(
            body.model_dump(mode="json"),
            ("submitted_at", "materials", "claimed_readiness", "notes"),
        )
    )
    conn.execute(
        "INSERT INTO defense_records VALUES (?,?,?,?,'submission','team',?,?,?,?)",
        (
            record,
            project,
            member,
            epoch,
            key,
            _digest(body.model_dump(mode="json")),
            encode(snapshot),
            now,
        ),
    )
    return record
