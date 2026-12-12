"""Project completion records based on team-visible, checkable work."""

import json
from uuid import uuid4

from backend.ai.hako_context import check_material, select_fields
from backend.api.defense_models import EpilogueView
from backend.database.hako import stale_jobs
from backend.database.launch import stages
from backend.database.store import encode
from backend.services import defense
from backend.services.errors import DomainError
from backend.services.verification import verification_context


def projection(conn, project, actor, now):
    defense._actor(conn, project, actor, now)
    return current(conn, project)


def current(conn, project):
    row = conn.execute(
        "SELECT id,completed_at,snapshot FROM project_outcomes WHERE project_id=?", (project,)
    ).fetchone()
    if row:
        return json.loads(row[2]) | {
            "outcome_id": row[0],
            "completed_at": row[1],
            "state": "completed",
        }
    _, _, concept, _, passport = stages(conn, project)
    readiness = defense._current(conn, project)
    _, _, work = verification_context(conn, project)
    facts = {
        "project_id": project,
        "concept_id": concept["id"] if concept else None,
        "goals": passport["data"]["goals"] if passport else [],
        "tasks": [
            select_fields(item, ("id", "title", "status", "version")) for item in work.values()
        ],
    } | select_fields(
        readiness, ("plan_id", "confirmed_readiness", "requirements", "results", "submission")
    )
    return facts | {
        "basis": defense._digest(facts),
        "defense": "not_recorded",
        "notes": None,
        "outcome_id": None,
        "completed_at": None,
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
    check_material(body.notes)
    result = str(uuid4())
    snapshot.update(defense=body.defense, notes=body.notes)
    snapshot["basis"] = defense._digest([result, snapshot])
    conn.execute(
        "INSERT INTO project_outcomes VALUES (?,?,?,?,?)",
        (project, result, actor, now, encode(snapshot)),
    )
    stale_jobs(conn, project, now)
    return result


def download(conn, project, actor, now, format_, expected_basis):
    snapshot = projection(conn, project, actor, now)
    if snapshot["basis"] != expected_basis:
        raise DomainError("version_conflict", "Основания итогового отчёта изменились.")
    output = EpilogueView.model_validate(snapshot).model_dump_json(indent=2)
    if format_ == "json":
        return output, "application/json", "json"
    contents = "\n".join(f"    {line}" for line in output.splitlines())
    return f"# Итог проекта HAKAI\n\n{contents}\n", "text/markdown", "md"
