"""Local consequences of changing one of an approved plan's inputs."""

from graphlib import TopologicalSorter

from backend.api.lobby_models import EventDetails
from backend.api.plan_models import PlanContent
from backend.database.launch import latest, participants
from backend.database.planning import mentor_reviewer_ids
from backend.services.launch import event_data, requirements
from backend.services.plan_calendar import availability, horizon_deadline, post_submission_issue


def _requirement_signature(item: dict | None) -> tuple | None:
    if item is None:
        return None
    source = item.get("source") or {}
    return (
        *(
            item.get(key)
            for key in ("description", "category", "mandatory", "origin", "weight", "points")
        ),
        *(
            source.get(key)
            for key in ("kind", "quote", "clarification_label", "clarification_text")
        ),
    )


def _by_membership(record: dict) -> dict:
    fields = ("primary", "additional", "responsibilities", "deliverables", "requirement_ids")
    return {
        assignment["membership_id"]: tuple(assignment.get(key) for key in fields)
        for assignment in record.get("assignments", [])
    }


def _selected_content(selection: dict | None) -> dict:
    if not selection:
        return {}
    data = selection["data"]
    for concept in data["concepts"]:
        if concept["id"] == data.get("selected_id"):
            return {
                key: concept.get(key) for key in ("problem", "solution", "value", "scenario", "mvp")
            }
    return {}


def _local_effects(conn, project: str, approved: dict, tasks: list[dict]) -> tuple[dict, list[str]]:
    old = approved["basis"]
    content = PlanContent.model_validate(approved["data"])
    old_req = requirements(conn, project, old)
    row = conn.execute(
        """SELECT id FROM requirement_revisions WHERE project_id=? AND kind='approved'
           ORDER BY draft_version DESC LIMIT 1""",
        (project,),
    ).fetchone()
    req_id = row[0] if row else None
    new_req = requirements(conn, project, {"requirements_id": req_id}) if req_id else {}
    changed = {
        ref
        for ref in old_req.keys() | new_req.keys()
        if _requirement_signature(old_req.get(ref)) != _requirement_signature(new_req.get(ref))
    }

    event = EventDetails.model_validate(event_data(conn, project))
    previous_event = EventDetails.model_validate(old["event"])
    profiles = participants(conn, project)
    reviewers = profiles.keys() | mentor_reviewer_ids(conn, project)
    points = {point.local_id: point for point in content.milestones}
    records = {task.local_id: task for task in content.tasks}
    refs_by_task = {}
    for card in content.tasks:
        point = points.get(card.milestone_id)
        refs_by_task[card.local_id] = {
            str(ref) for ref in card.requirement_ids + (point.requirement_ids if point else [])
        }
    allocated = set().union(*refs_by_task.values())
    unallocated = changed - allocated
    cross_cutting = any(
        item.get("category") in {"technical_constraint", "organizational_constraint"}
        for ref in unallocated
        for item in (old_req.get(ref) or {}, new_req.get(ref) or {})
    )

    old_passport = latest(conn, project, "passport", version=old["passport_version"])
    new_passport = latest(conn, project, "passport", state="approved")
    old_roles = _by_membership((old_passport or {}).get("data", {}).get("working_roles", {}))
    refined = latest(conn, project, "roles", state="approved", phase="refined")
    new_roles = _by_membership(refined["data"]) if refined else {}
    previous_selection = None
    current_selection = latest(conn, project, "concepts", state="approved")
    if old_passport:
        prior_concept = old_passport["data"]["concept"]
        previous_selection = {
            key: prior_concept.get(key)
            for key in ("problem", "solution", "value", "scenario", "mvp")
        }

    changed_criteria = set()
    changed_goals = False
    if old_passport and new_passport and old_passport["id"] != new_passport["id"]:
        before, after = old_passport["data"], new_passport["data"]
        before_criteria = {
            (c["requirement_id"], c["goal"], c["check"]) for c in before["success_criteria"]
        }
        after_criteria = {
            (c["requirement_id"], c["goal"], c["check"]) for c in after["success_criteria"]
        }
        changed_criteria = {ref for ref, _, _ in before_criteria ^ after_criteria if ref}
        changed_goals = any(goal for _, goal, _ in before_criteria ^ after_criteria)
    unspecified = []
    if not old_passport or not current_selection or not req_id:
        unspecified.append("source_unavailable")
    if cross_cutting:
        unspecified.append("unallocated_constraint_changed")
    if previous_event.constraints != event.constraints:
        unspecified.append("event_constraints_changed")
    if (
        previous_selection
        and current_selection
        and (previous_selection != _selected_content(current_selection) or changed_goals)
    ):
        unspecified.append("project_scope_changed")

    result = {}
    for task in tasks:
        id_, key = task["id"], task["local_id"]
        card = records.get(key)
        affected, unknown = [], [{"code": code} for code in unspecified]
        if card is None:
            unknown.append({"code": "task_basis_unavailable"})
            result[id_] = (affected, unknown)
            continue
        point = points.get(card.milestone_id)
        ref_changes = sorted(refs_by_task[key] & (changed | changed_criteria))
        if ref_changes:
            affected.append({"code": "requirement_changed", "requirement_ids": ref_changes})
        member = task["assignee_membership_id"]
        if member not in profiles or task["needs_assignment"]:
            affected.append({"code": "assignee_unavailable"})
        else:
            if old_roles.get(member) != new_roles.get(member):
                affected.append({"code": "working_role_changed"})
            windows = availability(profiles[member], event)
            if windows is None:
                unknown.append({"code": "availability_unknown"})
            elif any(
                not any(start <= piece.start and piece.end <= end for start, end in windows)
                for piece in card.work_intervals
            ):
                affected.append({"code": "availability_changed"})
        if task.get("reviewer_unavailable") or (
            task.get("reviewer_membership_id") and task["reviewer_membership_id"] not in reviewers
        ):
            affected.append({"code": "reviewer_unavailable"})

        # A later horizon leaves a previously committed task deadline in force.
        if (
            previous_event.starts_at,
            previous_event.submission_deadline,
            previous_event.defense_at,
        ) != (event.starts_at, event.submission_deadline, event.defense_at):
            limit = horizon_deadline(event, card.horizon)
            point_limit = horizon_deadline(event, point.horizon) if point else None
            if (
                not limit
                or card.deadline > limit
                or (
                    event.starts_at
                    and (card.planned_start or min(piece.start for piece in card.work_intervals))
                    < event.starts_at
                )
                or (point and (not point_limit or point.due_at > point_limit))
            ):
                affected.append({"code": "calendar_changed"})
        if previous_event.post_submission_preparation != event.post_submission_preparation:
            end = max(piece.end for piece in card.work_intervals)
            error, warning = post_submission_issue(
                event, card.horizon, end, card.phase == "defense"
            )
            if error:
                affected.append({"code": error})
            if warning:
                unknown.append({"code": warning})
        result[id_] = (affected, unknown)

    global_reasons = unspecified + (["unallocated_requirement_changes"] if unallocated else [])
    return result, global_reasons


def task_impact(conn, project: str, approved: dict, tasks: list[dict], stale: bool) -> dict:
    if stale or any(task.get("reviewer_unavailable") for task in tasks):
        effects, reasons = _local_effects(conn, project, approved, tasks)
    else:
        effects, reasons = {task["id"]: ([], []) for task in tasks}, []
    dependencies = {task["id"]: task["depends_on"] for task in tasks}
    for child in TopologicalSorter(dependencies).static_order():
        for parent in dependencies[child]:
            affected, unknown = effects[parent]
            reason = {"code": "dependency_needs_review", "dependency_id": parent}
            if affected:
                effects[child][0].append(reason)
            elif unknown:
                effects[child][1].append(reason)
    review = {}
    for id_, (affected, unknown) in effects.items():
        review[id_] = {
            "status": "affected" if affected else ("unknown" if unknown else "unaffected"),
            "reasons": affected + unknown,
        }
    return {
        "needs_review": stale or any(task.get("reviewer_unavailable") for task in tasks),
        "reasons": reasons,
        "affected_task_ids": [id_ for id_ in review if review[id_]["status"] == "affected"],
        "unknown_task_ids": [id_ for id_ in review if review[id_]["status"] == "unknown"],
        "unaffected_task_ids": [id_ for id_ in review if review[id_]["status"] == "unaffected"],
        "tasks": review,
    }
