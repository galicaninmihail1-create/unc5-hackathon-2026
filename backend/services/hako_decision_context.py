"""Live, team-visible facts for Hako to assess a human proposal."""

from datetime import datetime
from sqlite3 import Connection

from backend.ai.hako_context import select_fields
from backend.database.planning import basis, plan_version
from backend.services.launch import event_data
from backend.services.verification import latest_decisions, requirement_states, verification_context


def projection(conn: Connection, project: str, observed_at: str) -> dict:
    revision, requirements, tasks = verification_context(conn, project)
    plan = plan_version(conn, project, state="approved")
    current = basis(conn, project)
    passport = None
    if current:
        from backend.database.launch import stages

        passport = stages(conn, project)[-1]
    goals = passport["data"]["goals"][:10] if passport else []
    verification = requirement_states(conn, requirements, tasks, latest_decisions(conn, project))
    mandatory = [row for row in verification.values() if row["mandatory"]]
    status = {
        "plan_revision": plan["id"] if plan else None,
        "requirements_revision": revision,
        "plan_needs_review": bool(plan and plan["basis"] != current),
        "working_tasks": len(tasks),
        "confirmed_requirement_ids": [
            item["requirement_id"] for item in mandatory if item["state"] == "confirmed"
        ],
        "confirmed_result_ids": [
            task["result"]["id"]
            for task in tasks.values()
            if task.get("result") and task["result"]["confirmation_current"]
        ][:25],
    }
    obligations = [
        select_fields(item, ("requirement_id", "description", "state"))
        for item in mandatory
        if item["state"] != "confirmed"
    ][:16]
    event = event_data(conn, project)
    timings = select_fields(event, ("submission_deadline", "defense_at", "availability_end"))
    time_known = any(timings.values())
    if deadline := timings.get("submission_deadline"):
        timings["minutes_to_submission"] = int(
            (datetime.fromisoformat(deadline) - datetime.fromisoformat(observed_at)).total_seconds()
            // 60
        )
    timings["observed_at"] = observed_at
    dependencies = [
        {
            "task": row["id"],
            "title": row["title"],
            "status": row["status"],
            "unmet": row["unmet_dependency_ids"],
            "estimate_minutes": row["estimate_minutes"],
        }
        for row in tasks.values()
        if row["priority"] == "critical" or row["unmet_dependency_ids"]
    ][:24]
    workload = plan["validation"].get("workload", []) if plan and plan["basis"] == current else []
    declared_resources = [
        {"remaining_minutes": item["remaining_minutes"], "availability": item["availability"]}
        for item in workload
        if item.get("remaining_minutes") is not None
    ]
    resources = {
        "declared_planning_capacity_minutes": (
            sum(item["remaining_minutes"] for item in declared_resources)
            if declared_resources
            else None
        ),
        "people_with_declared_planning_capacity": len(declared_resources),
        "is_live_confirmation": False,
    }
    return {
        "facts": {
            "goal": {"known": bool(goals), "data": goals},
            "state": {"known": bool(plan), "data": status},
            "obligations": {"known": bool(revision), "data": obligations},
            "schedule": {"known": time_known, "data": timings},
            "resources": {"known": bool(declared_resources), "data": resources},
            "dependencies": {"known": bool(plan), "data": dependencies},
        },
        "resource_limitation": "Плановая доступность отражает заявления на момент утверждения.",
    }
