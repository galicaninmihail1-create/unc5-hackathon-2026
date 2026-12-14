"""Shared working snapshot for PDLC, Kanban, progress and the map."""

import json
from collections import Counter, defaultdict
from datetime import UTC, datetime
from sqlite3 import Connection, Row
from time import time

from backend.api.work_models import BoardFilter
from backend.config import Settings
from backend.database.launch import stages
from backend.database.planning import basis, plan_version
from backend.database.store import Database, Repository
from backend.services import governance_policy
from backend.services.auth import unauthenticated, user_for_session
from backend.services.errors import DomainError, not_found
from backend.services.hako_jobs import job_view
from backend.services.lobby import _snapshot
from backend.services.milestone_verification import point_state
from backend.services.planning import _review_tasks, working_actions
from backend.services.projects import require
from backend.services.verification import (
    latest_decisions,
    requirement_states,
    requirements_for_verification,
)
from backend.services.work_chapters import ACTIVE_CHAPTERS, chapters_view
from backend.services.work_progress import (
    STATUSES,
    confirmation_current,
    demonstration_state,
    work_progress,
)

WORLD_EVENTS = (
    "team_confirmed",
    "launch_roles_approved",
    "launch_concepts_approved",
    "launch_passport_approved",
    "plan_approved",
    "plan_task_started",
    "plan_task_complete",
    "plan_task_reopen",
    "requirement_verification_recorded",
    "milestone_confirmed",
    "technical_resource_changed",
)


def _basis(lobby: dict, revision: str | None, approved: dict | None, current: dict | None) -> dict:
    launch, event = lobby["launch"], lobby["project"].get("event", {})
    return {
        "lobby_version": lobby["lobby_version"],
        "team_confirmation": lobby["confirmation_status"],
        "expected_participants": lobby["expected_participants"],
        "active_participants": lobby["active_participants"],
        "missing_event_fields": lobby["missing_event_fields"],
        "case_status": lobby["case_status"],
        "case_version_id": lobby["case_version_id"],
        "effective_case_version_id": lobby["effective_case_version_id"],
        "requirements_revision_id": revision,
        "preliminary_roles_id": launch["preliminary_roles_id"],
        "selected_concept_id": launch["selected_concept_id"],
        "refined_roles_id": launch["refined_roles_id"],
        "passport_id": launch["passport_id"],
        "ready_for_planning": lobby["ready_for_planning"],
        "plan_id": approved["id"] if approved else None,
        "plan_version": approved["version"] if approved else None,
        "plan_needs_review": bool(approved and approved["basis"] != current),
        "starts_at": event.get("starts_at"),
        "submission_deadline": event.get("submission_deadline"),
        "defense_at": event.get("defense_at"),
        "post_submission_preparation": event.get("post_submission_preparation"),
    }


def _assignees(task: dict) -> list[str]:
    return [
        member
        for member in [task["assignee_membership_id"], *task["additional_assignee_membership_ids"]]
        if member
    ]


def _card(task: dict, reviewer: str | None, actions: dict) -> dict:
    result = task.get("result") or {}
    return {
        key: task.get(key)
        for key in (
            "id",
            "version",
            "title",
            "priority",
            "required",
            "integration",
            "phase",
            "horizon",
            "assignee_membership_id",
            "additional_assignee_membership_ids",
            "deadline",
            "depends_on",
            "milestone_id",
            "status",
        )
    } | {
        "reviewer_membership_id": reviewer,
        "work_status": task["execution"]["work_status"],
        "result_state": (
            "current"
            if result.get("confirmation_current")
            else "needs_review"
            if result.get("needs_review")
            else "pending"
            if result
            else "absent"
        ),
        "blockers": [
            {
                "id": entry["id"],
                "kind": entry["kind"],
                "source": entry["source"],
                "related_task_id": entry.get("related_task_id"),
            }
            for entry in task["execution"]["blockers"]
        ],
        "actions": actions,
    }


def _kanban(
    conn: Connection,
    project: str,
    member: str,
    role: str,
    tasks: list[dict],
    roster: dict,
    filters: BoardFilter,
    settings: Settings,
    restricted: bool,
) -> dict:
    selected = str(filters.membership_id) if filters.membership_id else None
    visible_tasks = {task["id"] for task in tasks}
    visible_members = (
        {member} | {assignee for task in tasks for assignee in _assignees(task)}
        if restricted
        else roster
    )
    if selected and selected not in visible_members:
        raise not_found("Участник проекта")
    columns = {status: [] for status in STATUSES}
    cards = []
    for task in tasks:
        assignees = _assignees(task)
        if (
            filters.phase
            and task["phase"] != filters.phase
            or filters.status
            and task["status"] != filters.status
            or filters.priority
            and task["priority"] != filters.priority
            or selected
            and selected not in assignees
            or filters.mine
            and (
                task["reviewer_membership_id"] != member
                if role == "mentor"
                else member not in assignees
            )
        ):
            continue
        reviewer = task["reviewer_membership_id"]
        card = _card(
            task,
            reviewer if reviewer in roster else None,
            working_actions(conn, project, task, member, role, settings),
        )
        if restricted:
            card["depends_on"] = [ref for ref in card["depends_on"] if ref in visible_tasks]
            card["milestone_id"] = None
            for blocker in card["blockers"]:
                if blocker["related_task_id"] not in visible_tasks:
                    blocker["related_task_id"] = None
            for action in card["actions"].values():
                action.pop("requirement_ids", None)
                if action.get("dependency_id") not in visible_tasks:
                    action.pop("dependency_id", None)
        columns[card["status"]].append(card["id"])
        cards.append(card)
    return {"columns": columns, "cards": cards}


def _reviewed_tasks(conn: Connection, project: str, tasks: list[dict]) -> dict:
    current = {
        task["result"]["id"]: task["id"]
        for task in tasks
        if task.get("result") and task["result"]["state"] != "draft"
    }
    reviewed = defaultdict(set)
    if current:
        for review_membership, revision in conn.execute(
            """SELECT reviewer_membership_id,revision_id
               FROM task_criterion_reviews WHERE project_id=?
               UNION SELECT membership_id,revision_id
               FROM critical_review_decisions WHERE project_id=?""",
            (project, project),
        ):
            if revision in current:
                reviewed[review_membership].add(current[revision])
    return reviewed


def _last_milestones(conn: Connection, project: str, points: list[dict], tasks: dict) -> dict:
    by_id = {point["id"]: point for point in points if point["state"] == "confirmed"}
    if not by_id:
        return {}
    result = {}
    for (point_id,) in conn.execute(
        """SELECT milestone_id FROM milestone_confirmations WHERE project_id=?
           GROUP BY milestone_id ORDER BY max(created_at) DESC, max(rowid) DESC""",
        (project,),
    ):
        if point_id in by_id:
            for task_id in by_id[point_id]["task_ids"]:
                card = tasks[task_id]
                if confirmation_current(card):
                    for member in _assignees(card):
                        result.setdefault(member, point_id)
    return result


def _placement(
    working, selected, published, milestone, planned, *, waiting_for_review=False
) -> dict:
    primary = selected or published or (working[0] if len(working) == 1 else None)
    if primary:
        location = "active_task"
        reason = (
            "selected_focus"
            if selected
            else "published_focus"
            if published
            else "single_active_task"
        )
        if published and not selected and published not in working:
            location, reason = "waiting", "published_task_blocked"
    elif working:
        location, reason = "active_tasks", "multiple_active_tasks"
    elif waiting_for_review:
        location, reason = "waiting", "task_awaiting_review"
    elif milestone:
        location, reason = "milestone", "last_confirmed_milestone"
    elif planned:
        location, reason = "waiting", "no_active_task"
    else:
        location, reason = "lobby", "working_plan_not_approved"
    return {
        "primary_task_id": primary,
        "focus_source": "selected"
        if selected
        else "published"
        if published
        else "single_active"
        if primary
        else "none",
        "placement": location,
        "placement_reason": reason,
        "last_confirmed_milestone_id": milestone,
    }


def _participants(
    conn: Connection,
    project: str,
    roster: dict,
    tasks: list[dict],
    points: list[dict],
    actor_membership: str,
    focus: str | None,
    planned: bool,
) -> list[dict]:
    _, pre, _, refined, _ = stages(conn, project)
    role_data = refined or pre
    roles = {
        entry["membership_id"]: entry
        for entry in (role_data or {}).get("data", {}).get("assignments", [])
    }
    assigned, review_queue = defaultdict(list), defaultdict(list)
    for task in tasks:
        for membership in _assignees(task):
            assigned[membership].append(task)
        if task["reviewer_membership_id"] and task["execution"]["work_status"] == "review":
            review_queue[task["reviewer_membership_id"]].append(task["id"])
    reviewed = _reviewed_tasks(conn, project, tasks)
    milestones = _last_milestones(conn, project, points, {task["id"]: task for task in tasks})
    persisted = {
        member: {
            "membership_id": member,
            "task_id": task,
            "version": version,
            "updated_at": updated,
            "actor_id": actor,
        }
        for member, task, version, updated, actor in conn.execute(
            "SELECT membership_id,task_id,version,updated_at,actor_id FROM work_focus "
            "WHERE project_id=?",
            (project,),
        )
    }
    priorities = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    result = []
    for membership, person in roster.items():
        cards = assigned[membership] if person["role"] != "mentor" else []
        assignment = roles.get(membership, {})
        working = [task["id"] for task in cards if task["status"] == "in_progress"]
        selected = focus if membership == actor_membership else None
        if selected and selected not in working:
            raise DomainError("focus_task_not_active", "Выберите свою активную задачу.", 422)
        saved = persisted.get(
            membership,
            {
                "membership_id": membership,
                "task_id": None,
                "version": 0,
                "updated_at": None,
                "actor_id": None,
            },
        )
        effective = next(
            (
                task["id"]
                for task in cards
                if task["id"] == saved["task_id"]
                and task["execution"]["work_status"] == "in_progress"
            ),
            None,
        )
        saved = saved | {"task_id": effective}
        recommendation = min(
            (task for task in cards if task["status"] == "todo"),
            key=lambda task: (
                priorities[task["priority"]],
                task["deadline"] is None,
                task["deadline"],
                task["id"],
            ),
            default=None,
        )
        submitted = [task["id"] for task in cards if task["execution"]["work_status"] == "review"]
        result.append(
            {
                "membership_id": membership,
                "display_name": person["display_name"],
                "system_role": person["role"],
                "avatar": person["avatar"],
                "primary_role": assignment.get("primary"),
                "additional_roles": assignment.get("additional", []),
                "assigned_task_ids": [task["id"] for task in cards],
                "working_task_ids": working,
                **_placement(
                    working,
                    selected,
                    effective,
                    milestones.get(membership),
                    planned,
                    waiting_for_review=bool(submitted or review_queue[membership]),
                ),
                "published_focus": saved,
                "next_task": {"task_id": recommendation["id"]} if recommendation else None,
                "available_task_ids": [task["id"] for task in cards if task["status"] == "todo"],
                "blocked_task_ids": [task["id"] for task in cards if task["status"] == "blocked"],
                "submitted_task_ids": submitted,
                "review_queue_task_ids": review_queue[membership],
                "reviewed_task_ids": sorted(reviewed[membership]),
                "confirmed_task_ids": [task["id"] for task in cards if confirmation_current(task)],
            }
        )
    return result


def _hako_activity(
    conn: Connection, project: str, settings: Settings, tasks: list[dict]
) -> list[dict]:
    conn.row_factory = Row
    by_id = {task["id"]: task for task in tasks}
    rows = conn.execute(
        """SELECT * FROM ai_jobs AS job
           WHERE project_id=? AND operation<>'conversation' AND (
               state IN ('queued','running') OR rowid IN (
                   SELECT max(rowid) FROM ai_jobs WHERE project_id=?
                   AND operation<>'conversation' GROUP BY operation
               )
           )
           ORDER BY state IN ('queued','running') DESC, rowid DESC LIMIT 32""",
        (project, project),
    ).fetchall()
    activity = []
    for row in rows:
        task = (
            by_id.get(json.loads(row["input"]).get("task_id"))
            if row["operation"] == "result_review"
            else None
        )
        job = job_view(conn, row, settings, task=task)
        state = job["state"]
        if (
            state in {"queued", "running"}
            and not settings.case_ai_available()
            or (state == "failed" and job["error_code"] == "ai_unavailable")
        ):
            state = "unavailable"
        elif (
            state == "succeeded"
            and job["proposal_id"]
            and conn.execute(
                """SELECT 1 FROM ai_proposals WHERE project_id=? AND id=?
               AND review_status='pending' AND validation_status='valid'""",
                (project, job["proposal_id"]),
            ).fetchone()
        ):
            state = "needs_review"
        activity.append(
            {
                "operation": job["operation"],
                "job_id": job["id"],
                "state": state,
                "error_code": job["error_code"],
            }
        )
    return activity


def _world(
    conn: Connection,
    project: str,
    roster: dict,
    tasks: list[dict],
    chapters: list[dict],
    settings: Settings,
    restricted: bool,
    points: list[dict],
    member: str,
    focus: str | None,
    planned: bool,
) -> dict:
    events, jobs = [], []
    if not restricted:
        markers = ",".join("?" for _ in WORLD_EVENTS)
        events = [
            {"kind": kind, "occurred_at": datetime.fromtimestamp(at, UTC)}
            for kind, at in conn.execute(
                f"""SELECT kind,occurred_at FROM membership_events
                    WHERE project_id=? AND kind IN ({markers}) ORDER BY rowid DESC LIMIT 12""",
                (project, *WORLD_EVENTS),
            )
        ]
        if roster[member]["role"] != "mentor":
            jobs = _hako_activity(conn, project, settings, tasks)
    active = [chapter["id"] for chapter in chapters if chapter["state"] in ACTIVE_CHAPTERS]
    available = [chapter["id"] for chapter in chapters if chapter["accessible"]]
    actionable = {"available", "in_progress", "waiting_review", "needs_review"}
    focus_chapters = [
        chapter["id"]
        for chapter in chapters
        if chapter["accessible"] and chapter["state"] in actionable
    ]
    if restricted:
        focus_chapters = []
        roster = {member: roster[member]}
    active_work = Counter(task["phase"] for task in tasks if task["status"] == "in_progress")
    primary = max(focus_chapters, key=active_work.__getitem__, default=None)
    return {
        "participants": _participants(conn, project, roster, tasks, points, member, focus, planned),
        "active_chapter_ids": active,
        "available_chapter_ids": available,
        "team_focus_chapter_ids": focus_chapters,
        "primary_team_focus_chapter_id": primary,
        "team_focus_source": "active_work"
        if primary and active_work[primary]
        else "available_chapter"
        if primary
        else "none",
        "hako_availability": (
            "restricted"
            if restricted
            else "available"
            if settings.case_ai_available()
            else "unavailable"
        ),
        "hako_activity": jobs,
        "recent_events": events,
    }


def _points(
    conn: Connection, project: str, plan_id: str, tasks: dict, reqs: dict, latest: dict
) -> list[dict]:
    result = []
    point_tasks = defaultdict(list)
    for task in tasks.values():
        point_tasks[task["milestone_id"]].append(task["id"])
    for identifier, raw in conn.execute(
        """SELECT id,data FROM plan_milestones WHERE plan_id=? AND project_id=? ORDER BY rowid""",
        (plan_id, project),
    ):
        point = json.loads(raw) | {"id": identifier, "plan_id": plan_id}
        view = point_state(conn, project, point, reqs, tasks, latest)
        result.append(
            {
                "id": identifier,
                "title": point["title"],
                "phase": point["phase"],
                "version": view["version"],
                "state": view["state"],
                "blockers": view["blockers"],
                "task_ids": point_tasks[identifier],
                "integration_scope": view["integration_scope"],
                "requirement_ids": point["requirement_ids"],
            }
        )
    return result


def _project_readiness(plan, requirements, points, tasks):
    mandatory = {key: item for key, item in requirements.items() if item["mandatory"]}
    required_points = {
        task["milestone_id"] for task in tasks if task["required"] and task["milestone_id"]
    }
    applicable = [
        point
        for point in points
        if point["id"] in required_points
        or point["integration_scope"] == "final"
        or mandatory.keys() & set(point["requirement_ids"])
    ]
    confirmed = sum(row["state"] == "confirmed" for row in mandatory.values())
    confirmed_points = sum(row["state"] == "confirmed" for row in applicable)
    if not plan or not (mandatory or applicable):
        state = "not_defined"
    elif any(row["state"] == "needs_review" for row in [*mandatory.values(), *applicable]):
        state = "needs_review"
    elif confirmed == len(mandatory) and confirmed_points == len(applicable):
        state = "ready"
    else:
        state = "in_progress"
    return {
        "state": state,
        "required_milestones": len(applicable),
        "confirmed_milestones": confirmed_points,
        "mandatory_requirements": len(mandatory),
        "confirmed_requirements": confirmed,
    }


def read_work_state(
    database: Database,
    settings: Settings,
    project: str,
    actor: str,
    token: str | None,
    filters: BoardFilter,
) -> dict:
    with database.transaction() as repo:
        conn = repo.connection
        if user_for_session(conn, token).id != actor:
            raise unauthenticated()
        return project_work_state(repo, settings, project, actor, filters)


def project_work_state(
    repo: Repository,
    settings: Settings,
    project: str,
    actor: str,
    filters: BoardFilter,
    now: int | None = None,
) -> dict:
    """Build the work view inside an existing authenticated read transaction."""
    conn = repo.connection
    member, role, epoch = governance_policy.identity(conn, project, actor)
    restricted = role == "mentor" and not governance_policy.team_mentor(
        conn, project, member, epoch, int(time()) if now is None else now
    )
    lobby = _snapshot(
        conn,
        require(repo, "projects", project) | {"id": project},
        role,
        settings,
        include_launch_ai=False,
    )
    roster = {person["id"]: person for person in lobby["members"]}
    approved = plan_version(conn, project, state="approved")
    draft = plan_version(conn, project, state="draft") if not approved else None
    current = basis(conn, project)
    tasks, _ = _review_tasks(conn, project, approved, current) if approved else ([], None)
    revision, reqs = requirements_for_verification(conn, project)
    work_basis = _basis(lobby, revision, approved, current)
    progress, points, req_views = None, [], {}
    if restricted:
        tasks = [task for task in tasks if task["reviewer_membership_id"] == member]
    else:
        by_id = {task["id"]: task for task in tasks}
        latest = latest_decisions(conn, project)
        req_views = requirement_states(conn, reqs, by_id, latest)
        if approved:
            points = _points(conn, project, approved["id"], by_id, reqs, latest)
        demo = "unknown"
        if (
            approved
            and work_basis["defense_at"]
            and not approved["data"].get("demo_not_applicable_reason")
        ):
            demo = demonstration_state(conn, project, by_id)
        progress = work_progress(work_basis, approved, tasks, req_views, points, demonstration=demo)
    focus = str(filters.focus_task_id) if filters.focus_task_id else None
    if focus and all(task["id"] != focus for task in tasks):
        raise not_found("Задача рабочего плана")
    chapters = chapters_view(
        lobby, work_basis, draft, tasks, points, req_views, restricted=restricted
    )
    if restricted:
        for field in work_basis:
            if field.endswith("_id"):
                work_basis[field] = None
        work_basis["plan_version"] = None
        chapters = [
            chapter | {"active_membership_ids": []} for chapter in chapters if chapter["task_ids"]
        ]
    return {
        "project_id": project,
        "scope": "assigned_reviews" if restricted else "team",
        "basis": work_basis,
        "kanban": _kanban(
            conn, project, member, role, tasks, roster, filters, settings, restricted
        ),
        "chapters": chapters,
        "milestones": [
            {key: value for key, value in point.items() if key != "requirement_ids"}
            for point in points
        ],
        "world": _world(
            conn,
            project,
            roster,
            tasks,
            chapters,
            settings,
            restricted,
            points,
            member,
            focus,
            bool(approved),
        ),
        "progress": progress,
        "project_readiness": None
        if restricted
        else _project_readiness(approved, req_views, points, tasks),
    }
