"""Programmatic progress metrics over the current working basis."""

from collections import Counter
from sqlite3 import Connection

from backend.services.technical_state import current_resources, latest_run, run_basis_current

STATUSES = ("todo", "in_progress", "blocked", "review", "done", "deferred", "canceled")
REQUIREMENT_STATES = (
    "unplanned",
    "planned",
    "in_progress",
    "needs_review",
    "confirmed",
    "not_fulfilled",
)
DEFENSE_ITEMS = (
    "mvp",
    "mandatory_requirements",
    "demonstration",
    "presentation",
    "testing",
    "problem_relevance",
    "target_audience",
    "alternatives",
    "product_value",
    "differentiators",
    "technical_implementation",
    "speaker_assignment",
    "jury_criteria",
)


def confirmation_current(task: dict) -> bool:
    return bool((task.get("result") or {}).get("confirmation_current"))


def indicator(numerator: int, denominator: int, missing: str | None, empty: str) -> dict:
    return {
        "numerator": numerator,
        "denominator": denominator,
        "percent": round(100 * numerator / denominator, 2) if denominator else None,
        "basis_state": "missing" if missing else "defined" if denominator else "empty",
        "reason": missing or (empty if not denominator else None),
    }


def critical_progress(plan: dict | None, tasks: list[dict], points: list[dict]) -> dict:
    critical = [task for task in tasks if task["required"] and task["priority"] == "critical"]
    # Integration proves interaction between results. Ordinary milestones certify
    # their existing results and do not add another unit for that same decision.
    stale_point_ids = {
        task["milestone_id"]
        for task in tasks
        if task["required"] and task["milestone_id"] and not confirmation_current(task)
    }
    confirmed_point_ids = {
        point["id"]
        for point in points
        if point["state"] == "confirmed" and point["id"] not in stale_point_ids
    }
    integration_points = {
        task["milestone_id"] for task in critical if task["integration"] and task["milestone_id"]
    }
    required_points = [
        point
        for point in points
        if point["id"] in integration_points or point["integration_scope"] == "final"
    ]
    confirmed = [
        task
        for task in critical
        if confirmation_current(task)
        and (not task["integration"] or task["milestone_id"] in confirmed_point_ids)
    ]
    confirmed_points = [point for point in required_points if point["id"] in confirmed_point_ids]
    return indicator(
        len(confirmed) + len(confirmed_points),
        len(critical) + len(required_points),
        None if plan else "approved_plan_missing",
        "critical_basis_empty",
    ) | {
        "required_task_ids": [task["id"] for task in critical],
        "required_milestone_ids": [point["id"] for point in required_points],
        "confirmed_task_ids": [task["id"] for task in confirmed],
        "confirmed_milestone_ids": [point["id"] for point in confirmed_points],
    }


def demonstration_state(conn: Connection, project: str, tasks: dict) -> str:
    approved = {item["id"]: item for item in current_resources(conn, project)}
    demos = {
        key
        for key, item in approved.items()
        if item["kind"] == "artifact" and item["data"]["resource_type"] == "demonstration"
    }
    if not demos:
        return "unknown"
    memo = {}
    for key, item in approved.items():
        if item["kind"] != "scenario":
            continue
        run = latest_run(approved, key)
        if (
            run
            and run["data"]["build_revision_id"] in demos
            and run["approval_input"]["outcome"] == "passed"
            and run_basis_current(run, approved, tasks, memo)
            and all(
                confirmation_current(tasks[proof["task_id"]]) for proof in run["data"]["proofs"]
            )
        ):
            return "confirmed"
    return "pending"


def defense_progress(
    plan: dict | None,
    defense_at: str | None,
    requirements: dict,
    points: list[dict],
    demonstration: str,
) -> dict:
    if not defense_at or not plan:
        return indicator(0, 0, "defense_checklist_undefined", "") | {
            "checklist_basis": None,
            "items": [],
        }
    # The spec baseline applies to a scheduled defense. Managed event-specific
    # checklist revisions and positive attestations for the remaining items belong to BE-011.
    states = dict.fromkeys(DEFENSE_ITEMS, "unknown")
    mandatory = requirements["denominator"]
    states["mandatory_requirements"] = (
        "unknown"
        if not mandatory
        else "confirmed"
        if requirements["numerator"] == mandatory
        else "pending"
    )
    final = [point for point in points if point["integration_scope"] == "final"]
    if final:
        states["technical_implementation"] = (
            "confirmed" if all(point["state"] == "confirmed" for point in final) else "pending"
        )
    states["demonstration"] = (
        "not_applicable" if plan["data"].get("demo_not_applicable_reason") else demonstration
    )
    applicable = [state for state in states.values() if state != "not_applicable"]
    return indicator(
        applicable.count("confirmed"), len(applicable), None, "defense_checklist_empty"
    ) | {
        "checklist_basis": "event_default",
        "items": [{"id": key, "required": True, "state": state} for key, state in states.items()],
    }


def work_progress(
    basis: dict,
    plan: dict | None,
    tasks: list[dict],
    requirements: dict,
    points: list[dict],
    *,
    demonstration: str = "unknown",
) -> dict:
    by_status = Counter(task["status"] for task in tasks)
    excluded = by_status["canceled"] + by_status["deferred"]
    confirmed = sum(confirmation_current(task) for task in tasks if task["status"] == "done")
    obligation_count = sum(task["required"] for task in tasks)
    task_progress = indicator(
        by_status["done"],
        len(tasks) - excluded,
        None if plan else "approved_plan_missing",
        "no_eligible_tasks",
    ) | {
        "task_count": len(tasks),
        "status_counts": {status: by_status[status] for status in STATUSES},
        "confirmed_count": confirmed,
        "stale_done_count": by_status["done"] - confirmed,
        "required_count": obligation_count,
        "optional_count": len(tasks) - obligation_count,
        "excluded_deferred_count": by_status["deferred"],
        "excluded_canceled_count": by_status["canceled"],
        "plan_id": basis["plan_id"],
    }
    revision = basis["requirements_revision_id"]
    states = Counter(item["state"] for item in requirements.values() if item["mandatory"])
    requirement_progress = indicator(
        states["confirmed"],
        states.total(),
        None if revision else "approved_requirements_missing",
        "mandatory_requirements_empty",
    ) | {
        "revision_id": revision,
        "state_counts": {state: states[state] for state in REQUIREMENT_STATES},
    }
    return {
        "task_completion": task_progress,
        "mandatory_requirements": requirement_progress,
        "critical_readiness": critical_progress(plan, tasks, points),
        "defense_readiness": defense_progress(
            plan, basis["defense_at"], requirement_progress, points, demonstration
        ),
    }
