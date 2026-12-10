"""Absolute deadlines and declared windows. CPM remains in plan_validation."""

from collections import defaultdict
from datetime import UTC, datetime, timedelta

from backend.api.lobby_models import Availability, EventDetails
from backend.api.plan_models import Horizon, PlanContent


def utc_now() -> datetime:
    return datetime.now(UTC)


def merge_intervals(intervals: list[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    merged = []
    for start, end in sorted(intervals):
        if merged and start <= merged[-1][1]:
            merged[-1] = merged[-1][0], max(end, merged[-1][1])
        else:
            merged.append((start, end))
    return merged


def availability(
    profile: dict, event: EventDetails, as_of: datetime | None = None
) -> list[tuple[datetime, datetime]] | None:
    submitted = profile.get("availability")
    if submitted is None:
        return None
    windows = []
    for entry in submitted:
        part = Availability.model_validate(entry)
        start = max(part.start, event.starts_at or part.start, as_of or part.start)
        end = min(part.end, event.availability_end or part.end)
        if start < end:
            windows.append((start, end))
    return merge_intervals(windows)


def horizon_deadline(event: EventDetails, horizon: Horizon | None) -> datetime | None:
    if horizon == "defense":
        return event.defense_at
    if horizon == "both":
        return (
            min(event.defense_at, event.submission_deadline)
            if (event.defense_at and event.submission_deadline)
            else None
        )
    return event.submission_deadline


def outside_event(
    start: datetime, end: datetime, event: EventDetails, horizon: Horizon | None
) -> bool:
    limit = horizon_deadline(event, horizon)
    return bool((event.starts_at and start < event.starts_at) or (limit and end > limit))


def post_submission_issue(
    event: EventDetails, horizon: Horizon | None, end: datetime, for_defense: bool
) -> tuple[str | None, str | None]:
    if horizon != "defense" or not event.submission_deadline or end <= event.submission_deadline:
        return None, None
    if not for_defense or event.post_submission_preparation == "forbidden":
        return "post_submission_work_forbidden", None
    if event.post_submission_preparation != "allowed":
        return None, "post_submission_rules_unknown"
    return None, None


def backward_report(
    plan: PlanContent, graph: dict, event: EventDetails, as_of: datetime | None
) -> tuple[dict, list[dict]]:
    floor = (
        max(moment for moment in (event.starts_at, as_of) if moment)
        if (event.starts_at or as_of)
        else None
    )
    report = {
        "earliest_work_at": floor,
        "submission_deadline": event.submission_deadline,
        "defense_at": event.defense_at,
        "timing": {},
    }
    if graph["status"] == "invalid_graph":
        return report, []

    successors = defaultdict(list)
    for edge in graph["edges"]:
        successors[edge["from"]].append(edge["to"])
    tasks = {task.local_id: task for task in plan.tasks}
    points = {point.local_id: point.due_at for point in plan.milestones}
    timing, errors = {}, []
    for key in reversed(graph["topological_order"]):
        task = tasks[key]
        bound = horizon_deadline(event, task.horizon)
        deadline = {"kind": "horizon", "at": bound, "ref": task.horizon or "submission"}
        candidates = [deadline] if bound else []
        if task.deadline:
            candidates.append({"kind": "task_deadline", "at": task.deadline, "ref": key})
        if point := points.get(task.milestone_id):
            candidates.append({"kind": "milestone", "at": point, "ref": task.milestone_id})
        unresolved = []
        for child in sorted(successors[key]):
            if start := timing[child]["latest_start_at"]:
                candidates.append({"kind": "dependent_task", "at": start, "ref": child})
            else:
                unresolved.append(child)
        finish = min((item["at"] for item in candidates), default=None)
        start = None
        if finish and bound and task.estimate_minutes is not None and not unresolved:
            try:
                start = finish - timedelta(
                    minutes=task.estimate_minutes + (task.autonomous_wait_minutes or 0)
                )
            except OverflowError:
                errors.append({"code": "calendar_range_exceeded", "task_id": key})
        if start and floor and start < floor:
            errors.append({"code": "backward_deadline_conflict", "task_id": key})
        timing[key] = {
            "horizon": task.horizon or "submission",
            "horizon_deadline": bound,
            "latest_start_at": start,
            "latest_finish_at": finish if not unresolved and bound else None,
            "bounds": candidates,
            "unresolved_successor_ids": unresolved,
            "missing_estimate": task.estimate_minutes is None,
        }
    report["timing"] = {key: timing[key] for key in graph["topological_order"]}
    return report, errors
