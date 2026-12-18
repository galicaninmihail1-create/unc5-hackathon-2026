"""Individual human attestations in the existing governance journal."""

import json

from backend.ai.hako_context import check_material
from backend.database.defense import project_archived, project_completed
from backend.services import technical_state
from backend.services.errors import DomainError
from backend.services.work_support import digest

EVENTS = {"declare_readiness", "record_defense", "record_result"}
COMMANDS = EVENTS | {"submit_project", "finalize_project"}


def last(conn, project, kind):
    return conn.execute(
        """SELECT id,payload,basis FROM governance_proposals
           WHERE project_id=? AND kind=? AND status='accepted'
           ORDER BY rowid DESC LIMIT 1""",
        (project, kind),
    ).fetchone()


def claim(conn, project, evidence):
    row = last(conn, project, "declare_readiness")
    if row:
        payload = json.loads(row[1])
        return {
            "decision_id": row[0],
            "claimed_readiness": payload["claimed_readiness"],
            "notes": payload["notes"],
            "current": json.loads(row[2])["source"]["evidence"] == evidence,
        }
    return None


def recorded(conn, project):
    data = {"actual_result": None, "defense": "not_recorded", "defense_source_id": None}
    if row := last(conn, project, "record_defense"):
        data.update(defense="confirmed_by_user", defense_source_id=row[0])
    if row := last(conn, project, "record_result"):
        data["actual_result"] = {
            "source": "human_statement",
            "source_id": row[0],
            "text": json.loads(row[1])["actual_result"],
        }
    return data


def supplement(conn, project, saved):
    """Late facts may fill empty fields. The original signed working snapshot is preserved."""
    from backend.services import retrospective

    added = False
    facts = recorded(conn, project)
    if saved["defense"] == "not_recorded" and facts["defense_source_id"]:
        saved.update(defense=facts["defense"], defense_source_id=facts["defense_source_id"])
        added = True
    if not saved.get("actual_result") and facts["actual_result"]:
        saved["actual_result"] = facts["actual_result"]
        added = True
    if retrospective.minimize(conn, project, saved) or added:
        retrospective.unknown(saved)
        saved["basis"] = digest(
            [
                saved["basis"],
                saved.get("defense_source_id"),
                saved.get("actual_result"),
                saved.get("retrospective"),
            ]
        )
    return saved


def validate_materials(conn, project, payload):
    check_material(payload)
    material = payload.get("materials") or {}
    refs = material.get("artifact_revision_ids", ())
    if not refs:
        return
    entries = {r["id"]: r for r in technical_state.current_resources(conn, project)}
    if len(set(refs)) != len(refs) or any(
        not (item := entries.get(ref))
        or item["kind"] != "artifact"
        or not technical_state.version_links_current(item["data"], entries)
        for ref in refs
    ):
        raise DomainError("version_conflict", "Уточните актуальные материалы сдачи.")


def source(conn, project, kind, payload):
    from backend.services import defense, epilogue

    validate_materials(conn, project, payload)
    if project_archived(conn, project):
        raise DomainError("project_archived", "Проект доступен только для чтения.")
    if kind in {"declare_readiness", "submit_project"}:
        if project_completed(conn, project):
            raise DomainError("project_completed", "Подготовка завершена.")
        current = defense._projection(conn, project)
        if current["basis"] != payload["expected_basis"] or not current["plan_id"]:
            raise DomainError("version_conflict", "Проверьте основания готовности.")
        return {"evidence": current["evidence_basis"], "basis": current["basis"]}
    state = epilogue.current(conn, project)
    if not state["plan_id"] or state["basis"] != payload["expected_basis"]:
        raise DomainError("version_conflict", "Изменились основания отчёта.")
    if kind == "record_defense" and state["defense"] != "not_recorded":
        raise DomainError("already_recorded", "Защита уже отмечена.")
    if kind == "record_result" and state.get("actual_result"):
        raise DomainError("already_recorded", "Итог уже зафиксирован.")
    return [state["basis"], state["archive_version"]]
