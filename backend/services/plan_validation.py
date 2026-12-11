"""Deterministic DAG, requirement coverage and scheduled capacity checks."""

from collections import Counter, defaultdict
from datetime import datetime, timedelta
from graphlib import CycleError, TopologicalSorter

from pydantic_core import to_jsonable_python

from backend.api.lobby_models import Availability, EventDetails
from backend.api.plan_models import PlanContent, PlanTask
from backend.services.coverage import assess_gaps
from backend.services.plan_calendar import (
    availability,
    backward_report,
    horizon_deadline,
    merge_intervals,
    outside_event,
    post_submission_issue,
)


def graph_report(tasks: list[PlanTask]) -> tuple[dict, list[dict]]:
    by_id = {task.local_id: task for task in tasks}
    issues = [
        {"code": "duplicate_task_id", "task_id": key}
        for key, count in Counter(task.local_id for task in tasks).items()
        if count > 1
    ]
    edges = []
    for task in tasks:
        for edge, count in Counter(task.depends_on).items():
            if count > 1:
                issues.append(
                    {
                        "code": "duplicate_dependency",
                        "task_id": task.local_id,
                        "dependency_id": edge,
                    }
                )
            if edge == task.local_id:
                issues.append({"code": "self_dependency", "task_id": task.local_id})
            elif edge not in by_id:
                issues.append(
                    {"code": "unknown_dependency", "task_id": task.local_id, "dependency_id": edge}
                )
            else:
                edges.append({"from": edge, "to": task.local_id})
    try:
        topology = list(
            TopologicalSorter(
                {
                    key: sorted(set(task.depends_on) & by_id.keys() - {key})
                    for key, task in sorted(by_id.items())
                }
            ).static_order()
        )
    except CycleError as exc:
        issues.append({"code": "dependency_cycle", "task_ids": exc.args[1]})
        topology = []
    graph = {
        "topological_order": topology if not issues else [],
        "edges": edges,
        "duration_minutes": None,
        "timing": {},
        "critical_task_ids": [],
        "critical_edges": [],
    }
    missing = [key for key, task in by_id.items() if task.estimate_minutes is None]
    graph["missing_estimate_task_ids"] = missing
    if issues or missing:
        graph["status"] = "invalid_graph" if issues else "missing_estimates"
        return graph, issues

    successors = defaultdict(list)
    for edge in edges:
        successors[edge["from"]].append(edge["to"])
    early, late = {}, {}
    for key in topology:
        task = by_id[key]
        start = max((early[parent][1] for parent in task.depends_on), default=0)
        early[key] = start, start + task.estimate_minutes
    duration = max((end for _, end in early.values()), default=0)
    for key in reversed(topology):
        end = min((late[next_key][0] for next_key in successors[key]), default=duration)
        late[key] = end - by_id[key].estimate_minutes, end
    timing = {
        key: {
            "early_start": early[key][0],
            "early_finish": early[key][1],
            "late_start": late[key][0],
            "late_finish": late[key][1],
            "float_minutes": late[key][0] - early[key][0],
        }
        for key in topology
    }
    critical = {key for key in topology if not timing[key]["float_minutes"]}
    return graph | {
        "status": "computed" if topology else "empty",
        "duration_minutes": duration,
        "timing": timing,
        "critical_task_ids": [key for key in topology if key in critical],
        "critical_edges": [
            edge
            for edge in edges
            if edge["from"] in critical
            and edge["to"] in critical
            and early[edge["from"]][1] == early[edge["to"]][0]
        ],
    }, issues


def _minutes(intervals: list[tuple[datetime, datetime]]) -> float:
    return sum((end - start).total_seconds() for start, end in intervals) / 60


def _window(part: Availability) -> tuple[datetime, datetime]:
    return part.start, part.end


def _check_calendar(
    start: datetime,
    end: datetime,
    event: EventDetails,
    horizon,
    as_of: datetime | None,
    for_defense: bool,
    identity: dict,
    errors: list[dict],
    warnings: list[dict],
    outside_code: str,
    *,
    own: bool = False,
) -> None:
    if not own and not horizon_deadline(event, horizon):
        errors.append({"code": "horizon_unavailable", **identity})
    if outside_event(start, end, event, horizon):
        errors.append({"code": outside_code, **identity})
    if as_of and start < as_of:
        errors.append({"code": "interval_in_past", **identity})
    error, warning = post_submission_issue(event, horizon, end, for_defense)
    if error:
        errors.append({"code": error, **identity})
    if warning:
        warnings.append({"code": warning, **identity})


def schedule_report(
    plan: PlanContent,
    people: dict,
    event: EventDetails,
    as_of: datetime | None = None,
    *,
    own: bool = False,
) -> tuple[list[dict], list[dict], list[dict]]:
    errors, warnings = [], []
    if not own and (not event.starts_at or not event.submission_deadline):
        errors.append({"code": "event_window_missing"})
    assigned = defaultdict(list)
    reservations = defaultdict(list)
    usage = defaultdict(list)
    windows = {}
    seen_titles, seen_work = set(), set()
    for task in plan.tasks:
        title = " ".join(task.title.casefold().split())
        fingerprint = (
            title,
            task.phase,
            str(task.assignee_membership_id),
            " ".join(task.expected_result.casefold().split()),
            " ".join(task.verification_method.casefold().split()),
        )
        if fingerprint in seen_work:
            errors.append({"code": "duplicate_task_work", "task_id": task.local_id})
        elif title in seen_titles:
            warnings.append({"code": "similar_task_title", "task_id": task.local_id})
        seen_titles.add(title)
        seen_work.add(fingerprint)
        task_id = task.local_id
        membership = str(task.assignee_membership_id)
        if membership not in people:
            errors.append({"code": "invalid_assignee", "task_id": task_id})
        assigned[membership].append(task)
        if task.estimate_minutes is None:
            warnings.append({"code": "missing_estimate", "task_id": task_id})
        if task.deadline is None:
            if not own:
                errors.append({"code": "deadline_missing", "task_id": task_id})
        elif outside_event(task.deadline, task.deadline, event, task.horizon):
            errors.append({"code": "deadline_outside_event", "task_id": task_id})
        intervals = sorted(_window(part) for part in task.work_intervals)
        if not intervals:
            if not own or task.planned_start is not None or task.planned_end is not None:
                errors.append({"code": "unscheduled_task", "task_id": task_id})
            continue
        first, last = intervals[0][0], max(end for _, end in intervals)
        start, end = task.planned_start or first, task.planned_end or last
        if (
            (task.planned_start is None) != (task.planned_end is None)
            or start > first
            or end < last
        ):
            errors.append({"code": "invalid_calendar_window", "task_id": task_id})
        _check_calendar(
            start,
            end,
            event,
            task.horizon,
            as_of,
            task.phase == "defense",
            {"task_id": task_id},
            errors,
            warnings,
            "interval_outside_event",
            own=own,
        )
        windows[task_id] = start, end
        if task.deadline is not None and end > task.deadline:
            errors.append({"code": "deadline_missed", "task_id": task_id})
        duration = _minutes(merge_intervals(intervals))
        if task.estimate_minutes is not None and duration < task.estimate_minutes:
            errors.append({"code": "insufficient_scheduled_minutes", "task_id": task_id})
        if task.autonomous_wait_minutes and (
            (end - start).total_seconds() / 60 < duration + task.autonomous_wait_minutes
        ):
            errors.append({"code": "insufficient_autonomous_wait", "task_id": task_id})
        usage[membership].extend((a, b, "task", task_id) for a, b in intervals)

    kinds = {reservation.kind for reservation in plan.reservations}
    required_reservations = {"integration", "testing", "submission", "contingency"}
    if not plan.demo_not_applicable_reason:
        required_reservations.add("demo_preparation")
    elif "demo_preparation" in kinds:
        errors.append({"code": "demo_reservation_conflicting_applicability"})
    if not own:
        for kind in sorted(required_reservations - kinds):
            errors.append({"code": "reservation_missing", "kind": kind})
    for index, reservation in enumerate(plan.reservations):
        membership = str(reservation.membership_id)
        if membership not in people:
            errors.append({"code": "invalid_reservation_assignee", "reservation_index": index})
        start, end = _window(reservation.window)
        identity = {"reservation_index": index}
        if reservation.kind == "submission" and reservation.horizon == "defense":
            errors.append({"code": "invalid_submission_horizon", **identity})
        _check_calendar(
            start,
            end,
            event,
            reservation.horizon,
            as_of,
            reservation.kind != "submission",
            identity,
            errors,
            warnings,
            "interval_outside_event",
            own=own,
        )
        reservations[membership].append((start, end))
        usage[membership].append((start, end, "reservation", str(index)))

    for task in plan.tasks:
        current = windows.get(task.local_id)
        for parent in task.depends_on:
            if current and parent in windows and windows[parent][1] > current[0]:
                errors.append(
                    {
                        "code": "dependency_order_violation",
                        "task_id": task.local_id,
                        "dependency_id": parent,
                    }
                )

    workload = []
    for membership, profile in people.items():
        available = availability(profile, event)
        remaining_availability = availability(profile, event, as_of)
        tasks = assigned[membership]
        records = sorted(usage[membership])
        if available is None and (records or (tasks and not own)):
            errors.append({"code": "availability_unknown", "membership_id": membership})
        latest_end, latest_ref = None, None
        for start, end, kind, ref in records:
            identity = {
                ("task_id" if kind == "task" else "reservation_index"): ref
                if kind == "task"
                else int(ref)
            }
            if available is not None and not any(a <= start and end <= b for a, b in available):
                errors.append(
                    {"code": "outside_availability", "membership_id": membership, **identity}
                )
            if latest_end is not None and start < latest_end:
                errors.append(
                    {
                        "code": "overlapping_work",
                        "membership_id": membership,
                        "overlaps_with": latest_ref,
                        **identity,
                    }
                )
            if latest_end is None or end > latest_end:
                latest_end, latest_ref = end, identity
        estimates = sum(task.estimate_minutes or 0 for task in tasks)
        unknown = [task.local_id for task in tasks if task.estimate_minutes is None]
        total_available = _minutes(available) if available is not None else None
        reserved = _minutes(reservations[membership])
        total_scheduled = _minutes([(a, b) for a, b, _, _ in records])
        demand = reserved + sum(
            max(
                task.estimate_minutes or 0,
                _minutes(merge_intervals([_window(part) for part in task.work_intervals])),
            )
            for task in tasks
        )
        remaining_capacity = (
            _minutes(remaining_availability) if remaining_availability is not None else None
        )
        remaining = (
            remaining_capacity - demand
            if remaining_capacity is not None and (records or not own)
            else None
        )
        if remaining is not None and remaining < 0:
            errors.append({"code": "capacity_exceeded", "membership_id": membership})
        workload.append(
            {
                "membership_id": membership,
                "availability": "unknown"
                if total_available is None
                else ("empty" if total_available == 0 else "declared"),
                "available_minutes": total_available,
                "remaining_available_minutes": remaining_capacity,
                "estimated_minutes": estimates if not unknown else None,
                "known_estimated_minutes": estimates,
                "missing_estimate_task_ids": unknown,
                "reserved_minutes": reserved,
                "scheduled_minutes": total_scheduled,
                "remaining_minutes": remaining if not unknown else None,
                "overload_minutes": max(0, -remaining)
                if remaining is not None and (remaining < 0 or not unknown)
                else None,
                "intervals": [
                    {"start": start.isoformat(), "end": end.isoformat(), "kind": kind, "ref": ref}
                    for start, end, kind, ref in records
                ],
            }
        )
    return workload, errors, warnings


def validate_plan(
    plan: PlanContent,
    people: dict,
    requirements: dict,
    event: EventDetails,
    *,
    mentor_reviewers: frozenset[str] = frozenset(),
    requirements_revision_id: str | None = None,
    as_of: datetime | None = None,
    own: bool = False,
) -> dict:
    graph, errors = graph_report(plan.tasks)
    workload, schedule_errors, warnings = schedule_report(plan, people, event, as_of, own=own)
    backward, calendar_errors = backward_report(plan, graph, event, as_of)
    schedule_errors.extend(calendar_errors)
    if not plan.tasks:
        errors.append({"code": "empty_plan"})

    covered, optional_coverage = defaultdict(list), defaultdict(list)
    milestones = {point.local_id: point for point in plan.milestones}
    milestones_by_req = defaultdict(list)
    tasks_by_point = defaultdict(list)
    if len(milestones) != len(plan.milestones):
        errors.append({"code": "duplicate_milestone_id"})
    for task in plan.tasks:
        task_id = task.local_id
        ids = {str(ref) for ref in task.requirement_ids}
        if len(ids) != len(task.requirement_ids):
            errors.append({"code": "duplicate_requirement", "task_id": task_id})
        for ref in sorted(ids - requirements.keys()):
            errors.append(
                {"code": "unknown_requirement", "task_id": task_id, "requirement_id": ref}
            )
        for ref in sorted(ids & requirements.keys()):
            (covered if task.required else optional_coverage)[ref].append(task_id)
        if task.required and not ids:
            errors.append({"code": "required_task_requirement_missing", "task_id": task_id})
        if not task.required and not task.optional_reason:
            errors.append({"code": "optional_reason_missing", "task_id": task_id})
        if task.milestone_id:
            if task.milestone_id not in milestones:
                errors.append({"code": "unknown_milestone", "task_id": task_id})
            else:
                tasks_by_point[task.milestone_id].append(task)
        point = milestones.get(task.milestone_id)
        if task.integration and (
            task.priority != "critical" or not point or not point.requires_integration_evidence
        ):
            errors.append({"code": "critical_integration_task_required", "task_id": task_id})
        if task.confirmation_policy == "milestone" and not task.milestone_id:
            errors.append({"code": "milestone_required", "task_id": task_id})
        assistants = [str(member) for member in task.additional_assignee_membership_ids]
        participants = {str(task.assignee_membership_id), *assistants}
        if len(participants) != len(assistants) + 1:
            errors.append({"code": "duplicate_assignee", "task_id": task_id})
        for member in sorted(set(assistants) - people.keys()):
            errors.append(
                {"code": "invalid_additional_assignee", "task_id": task_id, "membership_id": member}
            )
        reviewer = str(task.reviewer_membership_id)
        if (
            task.reviewer_membership_id
            and reviewer not in people
            and reviewer not in mentor_reviewers
        ):
            errors.append({"code": "invalid_reviewer", "task_id": task_id})
        solo_evidence = (
            len(people) == 1
            and task.confirmation_policy == "evidence"
            and bool(task.review_limitation)
            and not task.reviewer_membership_id
        )
        if (task.confirmation_policy == "reviewer" or task.priority == "high") and (
            (not task.reviewer_membership_id and not solo_evidence) or reviewer in participants
        ):
            errors.append({"code": "independent_reviewer_required", "task_id": task_id})
        named_milestone_reviewer = (
            task.confirmation_policy == "milestone"
            and task.reviewer_membership_id
            and reviewer not in participants
        )
        if (
            task.priority == "critical"
            and task.confirmation_policy != "reviewer"
            and not named_milestone_reviewer
        ):
            if len(people) > 1:
                errors.append({"code": "critical_reviewer_required", "task_id": task_id})
            elif task.confirmation_policy != "evidence" or not task.review_limitation:
                errors.append({"code": "critical_evidence_required", "task_id": task_id})
            else:
                warnings.append({"code": "critical_single_reviewer", "task_id": task_id})

    for point in plan.milestones:
        linked = tasks_by_point[point.local_id]
        if point.integration_scope and not point.requires_integration_evidence:
            errors.append({"code": "integration_point_required", "milestone_id": point.local_id})
        if not linked:
            errors.append({"code": "milestone_without_tasks", "milestone_id": point.local_id})
        _check_calendar(
            point.due_at,
            point.due_at,
            event,
            point.horizon,
            as_of,
            point.phase == "defense",
            {"milestone_id": point.local_id},
            schedule_errors,
            warnings,
            "milestone_outside_event",
            own=own,
        )
        for task in linked:
            if (task.deadline and task.deadline > point.due_at) or any(
                interval.end > point.due_at for interval in task.work_intervals
            ):
                errors.append(
                    {
                        "code": "milestone_due_before_task",
                        "milestone_id": point.local_id,
                        "task_id": task.local_id,
                    }
                )
        point_refs = {str(ref) for ref in point.requirement_ids}
        if len(point_refs) != len(point.requirement_ids):
            errors.append({"code": "duplicate_requirement", "milestone_id": point.local_id})
        for ref in sorted(point_refs):
            if ref not in requirements:
                errors.append(
                    {
                        "code": "unknown_requirement",
                        "milestone_id": point.local_id,
                        "requirement_id": ref,
                    }
                )
            elif not any(
                (task.required or not requirements[ref]["mandatory"])
                and ref in {str(item) for item in task.requirement_ids}
                for task in linked
            ):
                errors.append(
                    {
                        "code": "milestone_requirement_without_task",
                        "milestone_id": point.local_id,
                        "requirement_id": ref,
                    }
                )
            else:
                milestones_by_req[ref].append(point.local_id)

    coverage, missing = [], set()
    for ref, req in requirements.items():
        task_ids = covered[ref] if req["mandatory"] else covered[ref] + optional_coverage[ref]
        if req["mandatory"] and not task_ids:
            missing.add(ref)
        coverage.append(
            {
                "requirement_id": ref,
                "mandatory": req["mandatory"],
                "status": "planned" if task_ids else "unplanned",
                "verification_status": "unverified",
                "task_ids": task_ids,
                "optional_task_ids": optional_coverage[ref],
                "milestone_ids": milestones_by_req[ref],
            }
        )
    gaps, gap_errors = assess_gaps(plan.coverage_gaps, missing, requirements_revision_id)
    errors.extend(gap_errors)
    errors.extend(schedule_errors)
    if (
        graph["duration_minutes"] is not None
        and event.starts_at
        and event.availability_end
        and timedelta(minutes=graph["duration_minutes"]) > event.availability_end - event.starts_at
    ):
        errors.append({"code": "critical_path_exceeds_event"})
    schedule_infeasible = (
        not plan.tasks
        or bool(schedule_errors)
        or any(error["code"] == "critical_path_exceeds_event" for error in errors)
        or graph["status"] == "invalid_graph"
    )
    schedule_uncertain = graph["status"] == "missing_estimates" or (
        own and any(not task.work_intervals for task in plan.tasks)
    )
    schedule_status = (
        "infeasible" if schedule_infeasible else ("uncertain" if schedule_uncertain else "feasible")
    )
    return {
        "status": "invalid" if errors else "valid",
        "errors": errors,
        "warnings": warnings,
        "graph": graph,
        "calendar": to_jsonable_python(backward),
        "partial": bool(missing),
        "coverage_gaps": gaps,
        "schedule_feasible": schedule_status == "feasible",
        "schedule_status": schedule_status,
        "workload": workload,
        "coverage": coverage,
    }
