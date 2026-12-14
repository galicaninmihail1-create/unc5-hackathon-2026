"""Lightweight §19 review. No monitoring outside shared tasks, no external inference."""

from datetime import datetime
from sqlite3 import Connection

from backend.config import Settings
from backend.database.governance import own_project
from backend.services import governance_policy as policy
from backend.services.addressed import Addressed
from backend.services.launch import event_data
from backend.services.work_support import Work, digest


def interval(event: dict, settings: Settings, now: int) -> int | None:
    if not event.get("submission_deadline") or not event.get("starts_at"):
        return None
    deadline = datetime.fromisoformat(event["submission_deadline"]).timestamp()
    duration = deadline - datetime.fromisoformat(event["starts_at"]).timestamp()
    if not 0 < deadline - now or duration <= 0 or now < deadline - duration:
        return None
    periods = settings.hako_risk_review_minutes
    if deadline - now <= 10800:
        return 60 * periods[4]
    return 60 * periods[next((i for i, h in enumerate((12, 48, 168)) if duration <= h * 3600), 3)]


def _issues(work):
    return risks(work.tasks, work.now)


def risks(tasks: dict, now: int):
    """Use only dependencies visible in this working scope."""
    for task in tasks.values():
        if task["status"] in {"done", "canceled", "deferred"}:
            continue
        reasons = set()
        deadline = task["deadline"]
        if deadline:
            seconds = datetime.fromisoformat(deadline).timestamp() - now
            if seconds <= 0:
                reasons.add("overdue")
            elif seconds <= max(900, 60 * (task.get("estimate_minutes") or 0)):
                reasons.add("deadline_risk")
        if task["needs_assignment"]:
            reasons.add("assignment")
        if task["impact"]["status"] != "unaffected":
            reasons.add("plan_review")
        for b in task["execution"]["blockers"]:
            if b["source"] == "manual":
                reasons.add("blocker")
            if b["kind"] == "technical_context":
                reasons.add("technical_context")
            if b["kind"] == "dependency":
                parent = tasks.get(b["related_task_id"])
                if parent and (
                    parent["status"] in {"blocked", "canceled", "deferred"}
                    or task["execution"]["work_status"] == "in_progress"
                ):
                    reasons.add("dependency")
        if not reasons:
            continue
        yield task, sorted(reasons)


def review(conn: Connection, project: str, actor: str, now: int) -> list:
    member, _, _ = policy.identity(conn, project, actor)
    work = Work(conn, project, now)
    result = []
    for task, reasons in _issues(work):
        managers = work.managers(task)
        if member not in managers and member not in {
            task["assignee_membership_id"],
            *task["additional_assignee_membership_ids"],
        }:
            continue
        restricted = member in managers and managers[member][2] == "task"
        result.append(
            {
                "task_id": task["id"],
                "reasons": reasons,
                "task_version": task["version"],
                "deadline": task["deadline"],
                "responsible_id": task["assignee_membership_id"],
                "affected_task_ids": [] if restricted else task["execution"]["downstream_task_ids"],
                "action": "check_inputs"
                if set(reasons) & {"technical_context", "dependency", "plan_review"}
                else "arrange_help"
                if "blocker" in reasons
                else "review_route",
            }
        )
    return result


def scan(conn: Connection, project: str, now: int, settings: Settings) -> None:
    if conn.execute("PRAGMA user_version").fetchone()[0] < 37:
        return
    work = Work(conn, project, now)
    event = event_data(conn, project) if work.tasks else {}
    period = None if own_project(conn, project) else interval(event, settings, now)
    notices = Addressed(conn, project, "review", now, work.people)
    risks = list(_issues(work))
    signature = digest(
        [
            [
                task["id"],
                task["assignment_version"],
                task["deadline"],
                reasons,
                task["depends_on"],
                task["additional_assignee_membership_ids"],
            ]
            for task, reasons in risks
        ]
    )
    last = conn.execute(
        "SELECT basis,reviewed_at FROM work_review_schedule WHERE project_id=?", (project,)
    ).fetchone()
    if not period or not risks:
        conn.execute("DELETE FROM work_review_schedule WHERE project_id=?", (project,))
        last = None
    elif last is None or (last[0] != signature and now >= last[1] + period):
        conn.execute(
            """INSERT INTO work_review_schedule VALUES (?,?,?)
               ON CONFLICT(project_id) DO UPDATE SET
                   basis=excluded.basis,reviewed_at=excluded.reviewed_at""",
            (project, signature, now),
        )
        last = (signature, now)
    for task, reasons in risks:
        managers = work.managers(task)
        targets = dict(managers)
        for ref in [task["assignee_membership_id"], *task["additional_assignee_membership_ids"]]:
            if ref in work.people:
                targets[ref] = [ref, work.people[ref][2], "assignee", None]
        for member, _, scope, grant in targets.values():
            if "overdue" in reasons or "deadline_risk" in reasons:
                notices.send(
                    member,
                    "work_deadline",
                    "critical" if task["priority"] == "critical" else "warning",
                    [task["deadline"], "overdue" in reasons, task["assignment_version"]],
                    task=task["id"],
                    grant=grant,
                )
            if set(reasons) & {"technical_context", "dependency", "plan_review", "assignment"}:
                notices.send(
                    member,
                    "work_dependency",
                    "high",
                    [reasons, task["depends_on"], task["assignment_version"]],
                    task=task["id"],
                    grant=grant,
                )
            if last and last[0] == signature and member in managers and scope != "task":
                notices.send(member, "work_review", "info", last, grant=grant)
    notices.finish()
