"""Project completion records based on team-visible, checkable work."""

import json
from datetime import UTC, datetime
from uuid import uuid4

from backend.ai.hako_context import check_material, select_fields
from backend.api.defense_models import EpilogueView
from backend.database.hako import stale_jobs
from backend.database.launch import stages
from backend.database.membership import record_event
from backend.database.store import encode
from backend.services import defense, outcome_events, retrospective, sync_publish
from backend.services.errors import DomainError
from backend.services.verification import verification_context


def projection(conn, project, actor, now):
    defense._actor(conn, project, actor, now)
    return current(conn, project)


def current(conn, project):
    row = conn.execute(
        "SELECT id,completed_at,snapshot,archived_at,archive_version FROM project_outcomes "
        "WHERE project_id=?",
        (project,),
    ).fetchone()
    if row:
        saved = json.loads(row[2]) | {
            "outcome_id": row[0],
            "completed_at": row[1],
            "state": "completed",
            "archived_at": row[3],
            "archive_version": row[4],
        }
        if not saved.get("retrospective"):
            retrospective.historical(saved)
        return outcome_events.supplement(conn, project, saved)
    _, _, selection, _, passport = stages(conn, project)
    concept = None
    if selection:
        concept = next(
            (
                select_fields(item, ("id", "name", "idea"))
                for item in selection["data"]["concepts"]
                if item["id"] == selection["data"]["selected_id"]
            ),
            None,
        )
    readiness = defense._current(conn, project)
    _, _, work = verification_context(conn, project)
    facts = {
        "project_id": project,
        "concept_id": selection["id"] if selection else None,
        "concept": concept,
        "goals": passport["data"]["goals"] if passport else [],
        "route_changes": sorted(
            (
                {
                    "task_id": task["id"],
                    "task_version": event["version"],
                    **select_fields(event, ("kind", "at")),
                }
                for task in work.values()
                for event in task["history"]
                if event["kind"]
                in {
                    "calendar_replanned",
                    "route_replanned",
                    "deferred",
                    "canceled",
                    "restored",
                    "responsibility_changed",
                }
            ),
            key=lambda item: (item["at"], item["task_id"], item["task_version"]),
        ),
        "unresolved_blocker_task_ids": [
            item["id"] for item in work.values() if item["execution"]["blockers"]
        ],
        "tasks": [
            select_fields(item, ("id", "title", "status", "version")) for item in work.values()
        ],
    } | select_fields(
        readiness,
        (
            "plan_id",
            "confirmed_readiness",
            "requirements",
            "results",
            "submission",
            "readiness_claim",
            "actual_result",
            "defense",
            "defense_source_id",
        ),
    )
    facts["retrospective"] = retrospective.collect(conn, project, facts)
    retrospective.minimize(conn, project, facts)
    retrospective.unknown(facts)
    return facts | {
        "basis": defense._digest(facts),
        "notes": None,
        "outcome_id": None,
        "completed_at": None,
        "archived_at": None,
        "archive_version": 0,
        "state": "working",
    }


def finish(conn, project, actor, now, body):
    snapshot = projection(conn, project, actor, now)
    if snapshot["state"] == "completed":
        raise DomainError("already_completed", "Итог проекта уже зафиксирован.")
    if snapshot["basis"] != body.expected_basis:
        raise DomainError("version_conflict", "Основания итогового отчёта изменились.")
    if snapshot["plan_id"] is None:
        raise DomainError("plan_required", "Утвердите рабочий план проекта.")
    check_material(body.model_dump(mode="json"))
    if snapshot["defense"] == "confirmed_by_user" and body.defense != "confirmed_by_user":
        raise DomainError("version_conflict", "Уже записан факт защиты.")
    if body.actual_result and snapshot.get("actual_result"):
        raise DomainError("already_recorded", "Итог уже зафиксирован.")
    result = str(uuid4())
    if not snapshot.get("defense_source_id") and body.defense == "confirmed_by_user":
        snapshot["defense_source_id"] = result
    snapshot.update(defense=body.defense, notes=body.notes)
    retrospective.declared(snapshot, result, body)
    snapshot["basis"] = defense._digest([result, snapshot])
    conn.execute(
        """INSERT INTO project_outcomes (project_id,id,actor_id,completed_at,snapshot)
           VALUES (?,?,?,?,?)""",
        (project, result, actor, now, encode(snapshot)),
    )
    stale_jobs(conn, project, now)
    return result


def _archive_changed(conn, project, actor, archived):
    record_event(conn, project, actor, "project_changed", archived=archived)
    sync_publish.publish(
        conn,
        project,
        "team",
        "project_changed",
        project,
        None,
        actor,
        str(uuid4()),
        datetime.now(UTC).isoformat(),
    )


def archive(conn, project, actor, now, expected, proposal):
    current_row = conn.execute(
        """UPDATE project_outcomes SET archived_at=?,archive_version=archive_version+1
           WHERE project_id=? AND archive_version=? AND archived_at IS NULL RETURNING id""",
        (now, project, expected),
    ).fetchone()
    if current_row is None:
        raise DomainError("version_conflict", "Состояние архива проекта изменилось.")
    conn.execute(
        """UPDATE ai_jobs SET state='stale',error_code='context_changed',finished_at=?,
           lease_until=NULL,attempt_token=NULL
           WHERE project_id=? AND state IN ('queued','running')""",
        (now, project),
    )
    conn.execute(
        """UPDATE governance_proposals SET status='stale',version=version+1
           WHERE project_id=? AND status='pending' AND id<>?""",
        (project, proposal),
    )
    _archive_changed(conn, project, actor, True)
    return current_row[0]


def restore(conn, project, actor, expected):
    from backend.services import governance_policy

    _, role, _ = governance_policy.identity(conn, project, actor)
    if role != "teamlead":
        raise DomainError("forbidden", "Требуются полномочия тимлида.", 403)
    updated = conn.execute(
        """UPDATE project_outcomes SET archived_at=NULL,archive_version=archive_version+1
           WHERE project_id=? AND archive_version=? AND archived_at IS NOT NULL""",
        (project, expected),
    ).rowcount
    state = current(conn, project)
    if not updated and not (
        state["archived_at"] is None and state["archive_version"] == expected + 1
    ):
        raise DomainError("version_conflict", "Состояние архива проекта изменилось.")
    if updated:
        _archive_changed(conn, project, actor, False)
    return state


def download(conn, project, actor, now, format_, expected_basis):
    snapshot = projection(conn, project, actor, now)
    if snapshot["basis"] != expected_basis:
        raise DomainError("version_conflict", "Основания итогового отчёта изменились.")
    check_material(snapshot)
    output = EpilogueView.model_validate(snapshot).model_dump_json(indent=2)
    if format_ == "json":
        return output, "application/json", "json"
    return retrospective.markdown(snapshot, output), "text/markdown", "md"
