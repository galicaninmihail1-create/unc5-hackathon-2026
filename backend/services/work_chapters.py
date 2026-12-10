"""Derive lifecycle chapters from launch decisions and live work."""

from collections import defaultdict
from typing import get_args

from backend.api.plan_models import Phase
from backend.services.work_progress import confirmation_current

PHASES = get_args(Phase)
ACTIVE_CHAPTERS = {"in_progress", "waiting_review", "needs_review", "blocked"}


def launch_chapters(lobby: dict, basis: dict, draft: dict | None) -> dict:
    launch = lobby["launch"]
    event = not lobby["missing_event_fields"]
    team = basis["team_confirmation"] == "confirmed"
    skills = all(
        member["skills_complete"] for member in lobby["members"] if member["role"] != "mentor"
    )
    requirements = basis["requirements_revision_id"] is not None
    prologue = {
        "event_details": event,
        "team_confirmed": team,
        "skills_complete": skills,
        "approved_requirements": requirements,
        "preliminary_roles": bool(basis["preliminary_roles_id"]),
    }
    pending_candidate = bool(
        basis["case_version_id"] and basis["case_version_id"] != basis["effective_case_version_id"]
    )
    research = {
        "case_present": bool(basis["case_version_id"]),
        "requirements_approved": requirements,
    }
    concept = {
        "selected_concept": bool(basis["selected_concept_id"]),
        "refined_roles": bool(basis["refined_roles_id"]),
        "approved_passport": bool(basis["passport_id"]),
    }
    planning = {
        "ready_for_planning": basis["ready_for_planning"],
        "approved_plan": bool(basis["plan_id"]),
    }
    return {
        "team_assembly": (
            True,
            prologue,
            basis["team_confirmation"] == "needs_review"
            or launch["preliminary_roles"] == "needs_review",
            basis["active_participants"] > 1 or any(prologue.values()) or research["case_present"],
            not team and bool(lobby["composition_conditions"]) and event,
            lobby["composition_conditions"],
        ),
        "research": (
            True,
            research,
            False,
            research["case_present"],
            lobby["case_status"] == "failed" and not requirements,
            ["candidate_case_pending"] if pending_candidate else [],
        ),
        "concept": (
            bool(basis["preliminary_roles_id"]),
            concept,
            any(
                launch[stage] == "needs_review"
                for stage in ("concepts", "refined_roles", "passport")
            ),
            launch["has_concepts"] or any(concept.values()),
            False,
            [],
        ),
        "planning": (
            basis["ready_for_planning"],
            planning,
            basis["plan_needs_review"],
            draft is not None,
            False,
            [],
        ),
    }


def chapters_view(
    lobby: dict,
    basis: dict,
    draft: dict | None,
    tasks: list[dict],
    points: list[dict],
    requirements: dict,
    *,
    restricted: bool,
) -> list[dict]:
    phases, phase_points = defaultdict(list), defaultdict(list)
    for task in tasks:
        phases[task["phase"]].append(task)
    for point in points:
        phase_points[point["phase"]].append(point)
    launch = launch_chapters(lobby, basis, draft)
    chapters = []
    for order, phase in enumerate(PHASES):
        cards, checks = phases[phase], phase_points[phase]
        required = [task for task in cards if task["required"]]
        confirmed = sum(confirmation_current(task) for task in required)
        open_tasks = [
            task for task in cards if task["status"] in {"todo", "in_progress", "review", "blocked"}
        ]
        active = [task for task in open_tasks if task["status"] == "in_progress"]
        waiting = any(task["status"] == "review" for task in open_tasks) or any(
            point["state"] == "ready_for_review" for point in checks
        )
        stale = any(
            task["status"] == "done" and not confirmation_current(task) for task in required
        )
        stale |= any(point["state"] == "needs_review" for point in checks)
        blocked = (
            all(task["status"] == "blocked" for task in open_tasks)
            if open_tasks
            else any(point["blockers"] for point in checks)
        )
        accessible = bool(basis["plan_id"] and (cards or checks))
        limits = sorted(
            {blocker["kind"] for task in open_tasks for blocker in task["execution"]["blockers"]}
        )
        limits.extend(code for point in checks for code in point["blockers"])
        criteria = (
            {
                "required_tasks_current": len(required) == confirmed,
                "milestones_current": all(point["state"] == "confirmed" for point in checks),
            }
            if required or checks
            else {}
        )
        if phase in launch:
            accessible, launch_criteria, launch_stale, started, launch_blocked, launch_limits = (
                launch[phase]
            )
            accessible |= bool(cards or checks)
            criteria.update(launch_criteria)
            stale |= launch_stale
            blocked |= launch_blocked
            limits += launch_limits
            waiting |= phase == "research" and (
                lobby["has_requirements_draft"]
                or lobby["has_case_proposals"]
                and not basis["requirements_revision_id"]
            )
        else:
            started = False
        if phase == "testing" and (cards or checks):
            mandatory = [item["state"] for item in requirements.values() if item["mandatory"]]
            if mandatory:
                criteria["mandatory_requirements_current"] = all(
                    state == "confirmed" for state in mandatory
                )
            stale |= "needs_review" in mandatory and bool(required) and confirmed == len(required)
        if phase == "defense" and (basis["defense_at"] or cards or checks):
            accessible |= bool(basis["plan_id"] and basis["defense_at"])
            criteria["submission_or_defense_recorded"] = False
        if phase == "closure":
            criteria["closure_recorded"] = False
        if restricted:
            # Mentor sees shared launch states and their own review assignments only.
            if phase not in launch:
                criteria = {}
                limits = []
        complete = bool(criteria) and all(criteria.values())
        if stale:
            state = "needs_review"
        elif not accessible and not complete:
            state = "unavailable"
        elif blocked and not complete:
            state = "blocked"
        elif complete:
            state = "completed"
        elif waiting:
            state = "waiting_review"
        elif active or started or confirmed:
            state = "in_progress"
        else:
            state = "available"
        chapters.append(
            {
                "id": phase,
                "label_key": f"pdlc.{phase}",
                "order": order,
                "state": state,
                "accessible": accessible,
                "task_ids": [task["id"] for task in cards],
                "active_membership_ids": sorted(
                    {
                        member
                        for task in active
                        for member in [
                            task["assignee_membership_id"],
                            *task["additional_assignee_membership_ids"],
                        ]
                        if member
                    }
                ),
                "milestone_ids": [point["id"] for point in checks],
                "required_task_count": len(required),
                "confirmed_required_task_count": confirmed,
                "satisfied": [key for key, value in criteria.items() if value],
                "pending": [key for key, value in criteria.items() if not value],
                "limitations": sorted(set(limits)),
            }
        )
    return chapters
