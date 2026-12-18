"""Publish allowlisted invalidations and addressed notifications before commit."""

import json
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from sqlite3 import Connection
from uuid import uuid4

from backend.database.membership import live_project
from backend.database.mentor import review_source

RETAINED_EVENTS = 1000
COMMON = {
    "project_created",
    "project_changed",
    "case_candidate",
    "requirements_approved",
    "requirements_draft",
    "team_confirmed",
    "skills_changed",
    "membership_approved",
    "membership_left",
    "membership_removed",
    "ownership_transferred",
    "launch_roles_approved",
    "launch_concepts_approved",
    "launch_passport_approved",
    "launch_roles_draft",
    "launch_concepts_draft",
    "launch_passport_draft",
    "plan_approved",
    "plan_draft",
}
LEAD_ONLY = {"invitation_created", "invitation_revoked", "membership_requested"}
TASK_ALERTS = {
    "assignment_changed": ("task_assigned", "info"),
    "plan_task_started": ("task_started", "info"),
    "plan_task_blocker_added": ("task_blocked", "warning"),
    "plan_task_blocker_resolved": ("blocker_resolved", "info"),
    "plan_task_submit_for_review": ("review_requested", "info"),
    "plan_task_request_changes": ("changes_requested", "warning"),
    "plan_task_complete": ("task_completed", "info"),
    "plan_task_reopen": ("task_reopened", "warning"),
    "plan_task_canceled": ("task_canceled", "warning"),
    "plan_task_deferred": ("task_deferred", "info"),
    "plan_task_restored": ("task_restored", "info"),
    "task_available": ("task_available", "info"),
    "result_needs_review": ("result_needs_review", "high"),
}
PROJECT_ALERTS = {
    "membership_approved": ("member_joined", "info"),
    "launch_roles_approved": ("role_assigned", "info"),
    "milestone_confirmed": ("milestone_confirmed", "info"),
    "milestone_needs_review": ("milestone_needs_review", "high"),
    "chapter_completed": ("chapter_completed", "info"),
    "chapter_needs_review": ("chapter_needs_review", "high"),
    "technical_contract_approved": ("contract_changed", "warning"),
    "technical_run_failed": ("integration_failed", "high"),
    "scenario_needs_review": ("scenario_needs_review", "warning"),
    "hako_proposal_ready": ("hako_proposal_ready", "info"),
    "hako_failed": ("hako_failed", "warning"),
}
SCOPED_ALERTS = frozenset(
    {
        "mentor_feedback",
        "mentor_question",
        "mentor_answer",
        "moderation_critical",
        "moderation_reminder",
        "defense_review_due",
        "defense_critical_risk",
        "starter_offer",
        "handoff_offer",
        "package_outdated",
        "work_capacity_request",
        "practice_changed",
        "practice_return",
        "work_help_request",
        "work_help_changed",
        "work_escalation",
        "work_critical",
        "work_deadline",
        "work_replan",
        "work_dependency",
        "work_review",
    }
)
SCHEDULED_ALERTS = SCOPED_ALERTS | {"critical_blocker_reminder"}

NOTIFICATION_KINDS = frozenset(
    kind for kind, _ in (*TASK_ALERTS.values(), *PROJECT_ALERTS.values())
) | (SCHEDULED_ALERTS - {"defense_critical_risk", "work_critical", "moderation_critical"})
GROUPABLE = {"task_completed", "task_started", "milestone_confirmed", "blocker_resolved"}
REVIEW_EVENTS = {
    "assignment_changed",
    "plan_task_started",
    "plan_task_blocker_added",
    "plan_task_blocker_resolved",
    "plan_task_canceled",
    "plan_task_deferred",
    "plan_task_restored",
    "task_available",
    "review_context_changed",
    "plan_task_submit_for_review",
    "plan_task_request_changes",
    "plan_task_complete",
    "plan_task_reopen",
    "plan_task_criterion_reviewed",
    "plan_task_evidence_added",
    "plan_task_result_created",
    "plan_task_critical_review_recorded",
    "result_needs_review",
}
OBSERVE = {
    "project_changed",
    "project_created",
    "plan_approved",
    "requirements_approved",
    "team_confirmed",
    "skills_changed",
    "ownership_transferred",
    "membership_approved",
    "membership_left",
    "membership_removed",
    "assignment_changed",
    "milestone_confirmed",
    "requirement_verification_recorded",
    "plan_task_submit_for_review",
    "plan_task_request_changes",
    "plan_task_complete",
    "plan_task_reopen",
    "plan_task_canceled",
    "plan_task_deferred",
    "plan_task_restored",
    "plan_task_blocker_added",
    "plan_task_blocker_resolved",
    "launch_roles_approved",
    "launch_concepts_approved",
    "launch_passport_approved",
    "technical_binding_approved",
}


def stamp() -> str:
    return datetime.now(UTC).isoformat()


def personal(membership: str) -> str:
    return "member:" + membership


def areas(kind: str) -> list[str]:
    if kind == "work_packages_changed":
        return ["work", "hako"]
    if kind == "memory_changed":
        return ["memory"]
    if kind == "chat_changed":
        return ["chat"]
    if kind == "review_context_changed":
        return ["work", "world"]
    if kind == "review_basis_changed":
        return ["lobby", "work"]
    if kind == "notifications_changed":
        return ["notifications"]
    if kind == "work_focus_changed" or kind == "avatar_changed":
        return ["world"]
    if kind.startswith("hako_"):
        return ["hako", "world"]
    if kind.startswith("technical_") or kind == "scenario_needs_review":
        return ["technical", "work", "progress"]
    if kind.startswith(("plan_task_", "task_", "result_", "milestone_", "chapter_", "assignment_")):
        return ["work", "progress", "world"]
    if kind.startswith("invitation_"):
        return ["lobby"]
    return ["lobby", "work", "progress", "world"]


def publish(
    conn: Connection,
    project: str,
    channel: str,
    kind: str,
    object_id: str | None,
    version: int | None,
    actor: str | None,
    event_id: str,
    at: str,
) -> int:
    position = conn.execute(
        """INSERT INTO sync_channels VALUES (?,?,1)
           ON CONFLICT(project_id,channel) DO UPDATE SET position=position+1 RETURNING position""",
        (project, channel),
    ).fetchone()[0]
    ordinal = conn.execute(
        """INSERT INTO sync_events
           (id,project_id,channel,position,kind,object_id,version,actor_id,occurred_at,areas)
           VALUES (?,?,?,?,?,?,?,?,?,?) RETURNING ordinal""",
        (
            event_id,
            project,
            channel,
            position,
            kind,
            object_id,
            version,
            actor,
            at,
            json.dumps(areas(kind)),
        ),
    ).fetchone()[0]
    if position > RETAINED_EVENTS:
        conn.execute(
            "DELETE FROM sync_events WHERE project_id=? AND channel=? AND position<=?",
            (project, channel, position - RETAINED_EVENTS),
        )
    return ordinal


def marker(
    conn, project, kind, object_id=None, version=None, actor=None, subject=None, detail=None
):
    conn.execute(
        "INSERT INTO sync_pending VALUES (?,?,?,?,?,?,?)",
        (project, kind, object_id, version, actor, subject, detail),
    )


def roster(conn: Connection, project: str) -> dict:
    return {
        ref: (user, role, epoch, json.loads(disabled), frequency)
        for ref, user, role, epoch, disabled, frequency in conn.execute(
            """SELECT m.id,m.user_id,m.role,coalesce(e.version,0),coalesce(s.disabled,'[]'),
                      coalesce(s.frequency,'grouped')
               FROM project_memberships m LEFT JOIN sync_membership_epochs e ON e.membership_id=m.id
               LEFT JOIN notification_settings s ON s.user_id=m.user_id
               WHERE m.project_id=? AND m.state='active'""",
            (project,),
        )
    }


def task_links(conn: Connection, project: str) -> dict:
    links = {}
    for task, reviewer, status, member, ended, point in conn.execute(
        f"""SELECT t.id,r.member_id,
                  json_extract(t.data,'$.status'),
                  a.membership_id,a.ended,p.milestone_id FROM plan_tasks p
           JOIN tasks t ON t.id=p.task_id AND t.project_id=p.project_id
           LEFT JOIN {review_source(conn)} r ON r.task_id=p.task_id AND r.project_id=p.project_id
           LEFT JOIN task_assignments a ON a.task_id=p.task_id WHERE p.project_id=?""",
        (project,),
    ):
        links[task] = {
            "assignees": {member} if member and not ended else set(),
            "reviewer": reviewer,
            "status": status,
            "point": point,
        }
    for task, member in conn.execute(
        "SELECT task_id,membership_id FROM task_collaborators "
        "WHERE project_id=? AND ended_at IS NULL",
        (project,),
    ):
        links[task]["assignees"].add(member)
    return links


def _notify(
    conn,
    project,
    target,
    info,
    event_id,
    activity,
    kind,
    severity,
    object_id,
    task_id,
    at,
    *,
    affected=(),
):
    user, _, epoch, disabled, frequency = info
    if severity != "critical" and kind in disabled:
        return
    if not conn.execute(
        "INSERT OR IGNORE INTO notification_sources VALUES (?,?,?)", (event_id, target, kind)
    ).rowcount:
        return
    activity = conn.execute(
        """INSERT INTO notification_clock VALUES (?,1)
           ON CONFLICT(user_id) DO UPDATE SET position=position+1 RETURNING position""",
        (user,),
    ).fetchone()[0]
    group = (
        kind
        if severity in {"info", "warning"} and frequency == "grouped" and kind in GROUPABLE
        else None
    )
    basis = {"template": kind}
    if task_id or affected:
        basis["affected_task_ids"] = list(affected) or [task_id]
    recent = None
    if group:
        recent = conn.execute(
            """SELECT id,updated_at FROM notifications WHERE membership_id=? AND epoch=?
               AND group_key=? AND read_at IS NULL""",
            (target, epoch, group),
        ).fetchone()
        if recent and datetime.fromisoformat(at) - datetime.fromisoformat(recent[1]) > timedelta(
            minutes=5
        ):
            conn.execute("UPDATE notifications SET group_key=NULL WHERE id=?", (recent[0],))
            recent = None
    if recent:
        conn.execute(
            """UPDATE notifications SET event_id=?,activity=?,object_id=?,task_id=?,basis=?,
               updated_at=?,event_count=event_count+1 WHERE id=?""",
            (event_id, activity, object_id, task_id, json.dumps(basis), at, recent[0]),
        )
    else:
        conn.execute(
            """INSERT INTO notifications VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,NULL,?,1)""",
            (
                str(uuid4()),
                project,
                target,
                epoch,
                event_id,
                activity,
                kind,
                severity,
                object_id,
                task_id,
                json.dumps(basis),
                at,
                at,
                group,
            ),
        )
    publish(
        conn, project, personal(target), "notifications_changed", None, None, None, str(uuid4()), at
    )


def addressed_notice(
    conn: Connection,
    project: str,
    member: str,
    recipient,
    event_id: str,
    kind: str,
    severity: str,
    at: str,
    *,
    task_id: str | None = None,
    affected=(),
) -> None:
    if kind not in SCHEDULED_ALERTS:
        raise ValueError("Unregistered scheduled notification")
    _notify(
        conn,
        project,
        member,
        recipient,
        event_id,
        0,
        kind,
        severity,
        task_id or project,
        task_id,
        at,
        affected=affected,
    )


def _observe(conn: Connection, project: str) -> dict:
    from backend.config import Settings
    from backend.database.planning import basis, plan_version
    from backend.database.store import Repository
    from backend.services.lobby import _snapshot
    from backend.services.planning import _review_tasks
    from backend.services.projects import require
    from backend.services.verification import (
        latest_decisions,
        requirement_states,
        requirements_for_verification,
    )
    from backend.services.work_chapters import chapters_view
    from backend.services.work_state import _basis, _points

    if not live_project(conn, project):
        return {}
    lobby = _snapshot(
        conn,
        require(Repository(conn), "projects", project) | {"id": project},
        "teamlead",
        Settings(),
        include_launch_ai=False,
    )
    approved = plan_version(conn, project, state="approved")
    current = basis(conn, project)
    tasks, _ = _review_tasks(conn, project, approved, current) if approved else ([], None)
    lookup = {task["id"]: task for task in tasks}
    revision, reqs = requirements_for_verification(conn, project)
    latest = latest_decisions(conn, project)
    points = _points(conn, project, approved["id"], lookup, reqs, latest) if approved else []
    chapters = chapters_view(
        lobby,
        _basis(lobby, revision, approved, current),
        None,
        tasks,
        points,
        requirement_states(conn, reqs, lookup, latest),
        restricted=False,
    )
    return {
        "chapters": {row["id"]: row["state"] for row in chapters},
        "points": {row["id"]: row["state"] for row in points},
        "tasks": {
            task["id"]: [
                task["status"],
                bool((task.get("result") or {}).get("confirmation_current")),
            ]
            for task in tasks
        },
    }


def _save_observations(conn, project, current):
    conn.execute(
        """INSERT INTO sync_observations VALUES (?,?) ON CONFLICT(project_id)
           DO UPDATE SET states=excluded.states""",
        (project, json.dumps(current)),
    )


def seed_observations(conn: Connection) -> None:
    for (project,) in conn.execute("SELECT id FROM projects").fetchall():
        _save_observations(conn, project, _observe(conn, project))


def _transitions(conn, project):
    row = conn.execute(
        "SELECT states FROM sync_observations WHERE project_id=?", (project,)
    ).fetchone()
    previous = json.loads(row[0]) if row else {}
    current = _observe(conn, project)
    _save_observations(conn, project, current)
    changes = []
    for key, state in current.get("chapters", {}).items():
        old = previous.get("chapters", {}).get(key)
        if state != old and state in {"completed", "needs_review"}:
            changes.append(("chapter_" + state, key, None, None, None, None))
    for key, state in current.get("points", {}).items():
        if state == "needs_review" and previous.get("points", {}).get(key) == "confirmed":
            changes.append(("milestone_needs_review", key, None, None, None, None))
    for key, (state, fresh) in current.get("tasks", {}).items():
        old_state, old_fresh = previous.get("tasks", {}).get(key, (None, False))
        if old_state and (state != old_state or fresh != old_fresh):
            changes.append(("review_context_changed", key, None, None, None, None))
        if state == "todo" and old_state == "blocked":
            changes.append(("task_available", key, None, None, None, None))
        if state == "done" and old_fresh and not fresh:
            changes.append(("result_needs_review", key, None, None, None, None))
    return changes


def _contract_impact(conn, project, revision):
    row = conn.execute(
        "SELECT resource_id,data,version FROM technical_revisions WHERE id=? AND project_id=?",
        (revision, project),
    ).fetchone()
    if not row:
        return set(), set(), []
    resource, raw, version = row
    contract = json.loads(raw)
    tasks = set(contract["task_ids"])
    owners, scenarios = {contract["owner_id"]}, []
    components = set(contract["providers"] + contract["consumers"])
    previous = conn.execute(
        """SELECT id FROM technical_revisions WHERE project_id=? AND resource_id=?
           AND state='superseded' AND approved_at IS NOT NULL AND version<?
           ORDER BY version DESC LIMIT 1""",
        (project, resource, version),
    ).fetchone()
    replaced = previous[0] if previous else None

    for kind, identifier, data in conn.execute(
        """SELECT kind,resource_id,data FROM technical_revisions
           WHERE project_id=? AND state='approved' AND kind IN ('component','scenario')""",
        (project,),
    ):
        item = json.loads(data)
        if kind == "component" and identifier in components:
            owners.add(item["owner_id"])
        elif kind == "scenario" and replaced in item["contract_revisions"]:
            tasks.update(item["task_ids"])
            owners.add(item["owner_id"])
            scenarios.append(identifier)
    return tasks, owners, scenarios


def _emit(conn, project, change, people, links, dependents):
    kind, obj, version, actor, subject, detail = change
    if kind == "technical_run_approved" and detail == "failed":
        kind = "technical_run_failed"
    task_id = obj if obj in links else subject if subject in links else None
    task = links.get(task_id, {})
    reviewer = task.get("reviewer")
    lead = {ref for ref, (_, role, *_) in people.items() if role == "teamlead"}
    direct = set(task.get("assignees", ()))
    affected_tasks = {task_id} if task_id else set()
    affected_tasks.update(dependents.get(task_id, ()))
    scenarios = []
    if kind == "milestone_confirmed" or kind == "milestone_needs_review":
        affected_tasks.update(key for key, links_ in links.items() if links_["point"] == obj)
    if kind in {"milestone_confirmed", "milestone_needs_review"}:
        point = conn.execute(
            "SELECT json_extract(data,'$.integration_scope') FROM plan_milestones "
            "WHERE id=? AND project_id=?",
            (obj, project),
        ).fetchone()
        if point and point[0] == "final":
            direct.update(ref for ref, (_, role, *_) in people.items() if role != "mentor")
        direct.update(links[key].get("reviewer") for key in affected_tasks)
    if kind == "technical_run_failed":
        run = conn.execute(
            "SELECT data FROM technical_revisions WHERE id=? AND project_id=?",
            (subject, project),
        ).fetchone()
        if run:
            data = json.loads(run[0])
            affected_tasks.update(proof["task_id"] for proof in data["proofs"])
    if kind == "technical_contract_approved":
        contract_tasks, owners, scenarios = _contract_impact(conn, project, subject)
        affected_tasks.update(contract_tasks)
        direct.update(owners)
    if kind in {"launch_roles_approved"} and obj:
        data = conn.execute(
            "SELECT data FROM launch_versions WHERE id=? AND project_id=?", (obj, project)
        ).fetchone()
        if data:
            direct.update(item["membership_id"] for item in json.loads(data[0])["assignments"])
    if kind == "membership_approved":
        direct.add(obj)
    for key in affected_tasks:
        direct.update(links.get(key, {}).get("assignees", ()))
    if reviewer and kind == "plan_task_submit_for_review":
        direct.add(reviewer)

    event_id, at = str(uuid4()), stamp()
    audience = set()
    if kind == "review_context_changed":
        if reviewer in people and people[reviewer][1] == "mentor":
            publish(conn, project, personal(reviewer), kind, obj, None, None, event_id, at)
        return
    if kind in LEAD_ONLY:
        admins = lead
        if not admins and live_project(conn, project):
            from backend.services.governance_policy import explicit

            state = explicit(conn, project)
            if state:
                admins = {ref for ref, (user, *_) in people.items() if user == state[0]}
        audience.update(personal(ref) for ref in admins)
    elif kind == "notifications_changed":
        audience.add(personal(subject))
    else:
        audience.add("team")
        if kind in COMMON:
            publish(conn, project, "mentor", "review_basis_changed", None, None, None, event_id, at)
        if kind == "avatar_changed" and obj in people and people[obj][1] == "mentor":
            audience.add(personal(obj))
        if reviewer in people and people[reviewer][1] == "mentor" and kind in REVIEW_EVENTS:
            audience.add(personal(reviewer))
    position = 0
    for channel in sorted(audience):
        event_actor = (
            None
            if channel.startswith("member:")
            and people.get(channel[7:], (None, None))[1] == "mentor"
            else actor
        )
        position = max(
            position, publish(conn, project, channel, kind, obj, version, event_actor, event_id, at)
        )

    alert = TASK_ALERTS.get(kind) or PROJECT_ALERTS.get(kind)
    if alert:
        for target in lead | direct:
            if target not in people or (people[target][1] == "mentor" and target != reviewer):
                continue
            if (
                target not in lead
                and people[target][0] == actor
                and kind
                not in {
                    "hako_proposal_ready",
                    "hako_failed",
                }
            ):
                continue
            _notify(
                conn, project, target, people[target], event_id, position, *alert, obj, task_id, at
            )
    for scenario in scenarios:
        scenario_event = str(uuid4())
        seq = publish(
            conn,
            project,
            "team",
            "scenario_needs_review",
            scenario,
            None,
            actor,
            scenario_event,
            at,
        )
        for target in lead | direct:
            if target in people and people[target][1] != "mentor" and people[target][0] != actor:
                _notify(
                    conn,
                    project,
                    target,
                    people[target],
                    scenario_event,
                    seq,
                    "scenario_needs_review",
                    "warning",
                    scenario,
                    None,
                    at,
                )


def flush(conn: Connection) -> None:
    grouped = defaultdict(list)
    for project, *change in conn.execute("SELECT * FROM sync_pending ORDER BY rowid").fetchall():
        grouped[project].append(tuple(change))
    if not grouped:
        return
    conn.execute("DELETE FROM sync_pending")
    for project, changes in grouped.items():
        people = roster(conn, project)
        links = task_links(conn, project)
        dependents = defaultdict(set)
        for child, parent in conn.execute(
            "SELECT task_id,prerequisite_id FROM task_dependencies WHERE project_id=?", (project,)
        ):
            dependents[parent].add(child)
        focus = conn.execute(
            "SELECT membership_id,task_id,version,actor_id FROM work_focus "
            "WHERE project_id=? AND task_id IS NOT NULL",
            (project,),
        ).fetchall()
        for member, task, version, _actor in focus:
            card = links.get(task, {})
            if (
                member not in people
                or member not in card.get("assignees", ())
                or card.get("status") != "in_progress"
            ):
                conn.execute(
                    "UPDATE work_focus SET task_id=NULL,version=version+1,updated_at=? "
                    "WHERE membership_id=?",
                    (stamp(), member),
                )
                changes.append(("work_focus_changed", member, version + 1, None, None, None))
        if any(
            kind in OBSERVE or kind.startswith("technical_") and kind.endswith("_approved")
            for kind, *_ in changes
        ):
            changes.extend(_transitions(conn, project))
        for change in changes:
            _emit(conn, project, change, people, links, dependents)
        if any(
            kind in OBSERVE
            or kind.startswith(
                (
                    "membership_",
                    "technical_",
                    "governance_",
                    "plan_approved",
                    "plan_task_",
                    "assignment_",
                    "ownership_",
                    "project_",
                )
            )
            for kind, *_ in changes
        ):
            from backend.services import (
                mentor_feedback,
                mentor_overview,
                mentor_questions,
                package_delivery,
                practice,
                work_support,
            )

            work_support.refresh(conn, project)
            practice.refresh(conn, project)
            package_delivery.refresh(conn, project)
            mentor_feedback.refresh(conn, project)
            mentor_questions.refresh(conn, project)
            mentor_overview.refresh(conn, project)
