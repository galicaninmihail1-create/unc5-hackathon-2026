"""What can be established from shared evidence without executing the team's product."""

from datetime import datetime

from backend.database.planning import basis, plan_version
from backend.services import technical_state
from backend.services.errors import DomainError


def _seconds(value):
    return int(datetime.fromisoformat(value).timestamp()) if value else None


def _reserve(conn, project, plan, event, now):
    from backend.services import replanning

    rev, latest = replanning.latest(conn, project)
    if not plan or plan["basis"] != basis(conn, project):
        return rev, None
    submission = _seconds(event.get("submission_deadline"))
    defense = _seconds(event.get("defense_at"))
    extended = event.get("post_submission_preparation") == "allowed"
    totals = {}
    for reserve in latest.get("reservations", plan["data"].get("reservations", ())):
        window = reserve["window"]
        start = max(now, _seconds(window["start"]))
        stop = _seconds(window["end"])
        boundary = defense if extended and reserve.get("horizon") == "defense" else submission
        if boundary:
            stop = min(stop, boundary)
        if stop > start:
            key = reserve["kind"]
            totals[key] = totals.get(key, 0) + (stop - start) // 60
    return rev, totals


def _runs(conn, project, plan_id, tasks):
    missing, passed = [], []
    for (point,) in conn.execute(
        """SELECT id FROM plan_milestones WHERE plan_id=? AND project_id=?
           AND json_extract(data,'$.requires_integration_evidence')=1 ORDER BY id""",
        (plan_id, project),
    ):
        try:
            passed.extend(technical_state.integration_runs(conn, project, point, tasks))
        except DomainError as exc:
            if exc.code not in {"integration_evidence_required", "integration_main_flow_required"}:
                raise
            missing.append(point)
    return missing, passed


def review(conn, project, tasks, event, now):
    plan = plan_version(conn, project, state="approved")
    missing, passed = _runs(conn, project, plan["id"] if plan else None, tasks)
    revision, reserve = _reserve(conn, project, plan, event, now)
    live = {k: t for k, t in tasks.items() if t["status"] not in {"canceled", "done"}}
    assigned = {
        m
        for (m,) in conn.execute(
            "SELECT id FROM project_memberships WHERE project_id=? AND state='active' "
            "AND role IN ('teamlead','member')",
            (project,),
        )
    }
    unavailable = set()
    if conn.execute("PRAGMA user_version").fetchone()[0] >= 37:
        unavailable = {
            tid
            for (tid,) in conn.execute(
                """SELECT b.task_id FROM work_support s JOIN task_blockers b ON b.id=s.blocker_id
               WHERE s.project_id=? AND s.closed_at IS NULL AND b.resolved_at IS NULL
                 AND s.circumstance IN ('tool_exhausted','service_unavailable')""",
                (project,),
            )
            if tid in live
        }
    evidence = {r["id"]: r for r in technical_state.current_resources(conn, project)}
    approved = [
        r for r in evidence.values() if technical_state.version_links_current(r["data"], evidence)
    ]
    main = sorted(
        r["id"]
        for r in approved
        if r["kind"] == "scenario" and r["data"].get("purpose") == "main_flow"
    )
    architecture = sorted(
        r["id"] for r in approved if r["kind"] in {"component", "workspace", "contract"}
    )
    artifacts = sorted(r["id"] for r in approved if r["kind"] == "artifact")
    instructions = [
        "По актуальной версии сверить код и отчёты с критериями. "
        "Повторить тесты и приложить воспроизводимые доказательства.",
        "Проверить авторизацию, границы доступа и отсутствие секретов в демонстрации.",
        "Пройти основной сценарий через интерфейс и сопоставить наблюдения с контрактами.",
        "Сверить демонстрацию и презентацию с регламентом, "
        "доказательствами и известными ограничениями.",
    ]
    if missing:
        instructions.insert(
            0,
            "Запустить обязательные интеграционные сценарии. "
            "Зафиксировать результаты по актуальным версиям.",
        )
    if not main:
        instructions.append("Уточнить основной сценарий и критерий успешного прохождения.")
    if not architecture:
        instructions.append("Уточнить архитектуру, зависимости и границы компонентов.")
    if unavailable:
        instructions.insert(
            0, "Сохранить текущие результаты и согласовать доступный способ продолжения работы."
        )
    if (
        event.get("defense_at")
        and event.get("submission_deadline")
        and event.get("post_submission_preparation") != "allowed"
    ):
        instructions.append("Не рассчитывать на работу после сдачи без разрешения регламента.")
    return {
        "open_critical_task_ids": sorted(k for k, t in live.items() if t["priority"] == "critical"),
        "unassigned_task_ids": sorted(
            k for k, t in live.items() if t["assignee_membership_id"] not in assigned
        ),
        "resource_blocked_task_ids": sorted(unavailable),
        "missing_integration_milestone_ids": missing,
        "verified_run_ids": passed,
        "main_scenario_ids": main,
        "architecture_revision_ids": architecture,
        "artifact_revision_ids": artifacts,
        "route_revision": revision,
        "remaining_reserve_minutes": reserve,
        "post_submission_preparation": event.get("post_submission_preparation") or "unknown",
        "manual_checks": instructions,
    }
