"""R-02. Versioned working facts and optional local Hako advice for one current scope."""

from __future__ import annotations

import json
from datetime import datetime
from sqlite3 import Connection, Row
from time import time
from typing import TYPE_CHECKING
from uuid import uuid4

from backend.database.defense import project_completed
from backend.database.governance import own_project
from backend.database.launch import effective_case_id
from backend.database.membership import live_project
from backend.database.planning import plan_version
from backend.database.store import encode
from backend.services import governance_policy, sync_publish, work_review
from backend.services.errors import DomainError, not_found
from backend.services.launch import event_data
from backend.services.verification import latest_decisions, requirement_states, verification_context
from backend.services.work_progress import confirmation_current
from backend.services.work_support import digest

if TYPE_CHECKING:
    from backend.services.hako_jobs import JobService


def _signal(conn, project, member):
    sync_publish.publish(
        conn,
        project,
        sync_publish.personal(member),
        "review_basis_changed",
        None,
        None,
        None,
        str(uuid4()),
        sync_publish.stamp(),
    )


def _facts(conn, project, tasks, team, requirements, now):
    directions = {}
    work = []
    issues = {t["id"]: reasons for t, reasons in work_review.risks(tasks, now)}
    for task in tasks.values():
        confirmed = confirmation_current(task)
        blockers = [b["kind"] for b in task["execution"]["blockers"]]
        group = directions.setdefault(task["direction"], {"total": 0, "confirmed": 0, "blocked": 0})
        group["total"] += 1
        group["confirmed"] += int(confirmed)
        group["blocked"] += int(bool(blockers))
        risks = issues.get(task["id"], [])
        help_needed = None
        if blockers:
            help_needed = (
                "resolve_critical_blocker" if task["priority"] == "critical" else "check_inputs"
            )
        elif task["execution"]["work_status"] == "review":
            help_needed = "review_result"
        elif risks:
            help_needed = "review_route"
        work.append(
            {
                "task_id": task["id"],
                "version": task["version"],
                "title": task["title"],
                "direction": task["direction"],
                "status": task["status"],
                "priority": task["priority"],
                "deadline": task["deadline"],
                "confirmed": confirmed,
                "result_version": task["result"]["version"] if confirmed else None,
                "risks": risks,
                "blockers": blockers,
                "help_needed": help_needed,
            }
        )
    # A review of one task never infers progress, decision versions or dependencies elsewhere.
    decisions, items, deadlines = {}, [], {}
    if team:
        plan = plan_version(conn, project, state="approved")
        if plan:
            decisions["plan"] = plan["version"]
        decisions.update(
            conn.execute(
                """SELECT kind,max(version) FROM launch_versions
               WHERE project_id=? AND state='approved' GROUP BY kind ORDER BY kind""",
                (project,),
            )
        )
        for resource, version in conn.execute(
            """SELECT resource_id,version FROM technical_revisions
               WHERE project_id=? AND state='approved' ORDER BY resource_id""",
            (project,),
        ):
            decisions["technical:" + resource] = version
        revision, reqs = requirements
        if revision:
            decisions["requirements"] = conn.execute(
                "SELECT draft_version FROM requirement_revisions WHERE id=?", (revision,)
            ).fetchone()[0]
        states = requirement_states(conn, reqs, tasks, latest_decisions(conn, project))
        items = [
            {k: row[k] for k in ("requirement_id", "description", "mandatory", "state", "version")}
            for row in states.values()
        ]
        event = event_data(conn, project)
        if not own_project(conn, project):
            deadlines = {k: event[k] for k in ("submission_deadline", "defense_at") if event.get(k)}
    elif task_deadline := work[0]["deadline"]:
        deadlines["task"] = task_deadline
    return {
        "work": work,
        "directions": directions,
        "confirmed_tasks": sum(t["confirmed"] for t in work),
        "requirements": items if team else None,
        "confirmed_requirements": sum(r["state"] == "confirmed" for r in items) if team else None,
        "decision_versions": decisions,
        "deadlines": deadlines,
    }


def _row(conn, key):
    cursor = conn.cursor()
    cursor.row_factory = Row
    return cursor.execute(
        """SELECT o.*,j.state FROM mentor_overviews o LEFT JOIN ai_jobs j ON j.id=o.job_id
           WHERE o.project_id=? AND o.member_id=? AND o.scope_id=?""",
        key,
    ).fetchone()


def _retire(conn, job, now):
    if job is not None:
        conn.execute(
            """UPDATE ai_jobs SET state='stale',error_code='context_changed',finished_at=?,
               lease_until=NULL,attempt_token=NULL WHERE id=? AND state IN ('queued','running')""",
            (now, job),
        )


def _versions(row):
    return {
        "mentor_overview": {
            "member_id": row["member_id"],
            "scope_id": row["scope_id"],
            "basis": row["basis"],
            "revision": row["revision"],
            "template": "mentor-1",
        }
    }


class Review:
    """One current authorization and one ordered working projection in this transaction."""

    def __init__(self, conn, project, actor, task_id, *, work=None, now: int | None = None):
        self.conn, self.actor = conn, actor
        member, role, epoch = governance_policy.identity(conn, project, actor)
        self.now = int(time()) if now is None else now
        self.key = project, member, task_id or ""
        self.epoch, self.grant = epoch, None
        if role != "mentor":
            raise not_found("Область ментора")
        if task_id is None:
            self.grant = governance_policy.mentor_grant(conn, project, member, epoch, self.now)
            if not self.grant:
                raise not_found("Область ментора")
        revision, reqs, tasks = work or verification_context(conn, project)
        if task_id is not None:
            task = tasks.get(task_id)
            if not task or task["reviewer_membership_id"] != member:
                raise not_found("Область ментора")
            tasks = {task_id: task}
        self.tasks = list(tasks.values())
        self.facts = _facts(conn, project, tasks, task_id is None, (revision, reqs), self.now)
        self.basis = digest([self.key, epoch, self.grant, self.facts])
        self.cached = _row(conn, self.key)

    def store(self, reason: str) -> None:
        old = self.cached
        if old and old["basis"] == self.basis:
            return
        if any(t["help_needed"] == "resolve_critical_blocker" for t in self.facts["work"]):
            reason = "critical"
        if old:
            _retire(self.conn, old["job_id"], self.now)
        self.conn.execute(
            """INSERT INTO mentor_overviews
               (project_id,member_id,scope_id,epoch,grant_id,basis,revision,reason,prepared_at)
               VALUES (?,?,?,?,?,?,1,?,?) ON CONFLICT(project_id,member_id,scope_id)
               DO UPDATE SET epoch=excluded.epoch,grant_id=excluded.grant_id,basis=excluded.basis,
               revision=revision+1,reason=excluded.reason,prepared_at=excluded.prepared_at,
               job_id=NULL,advice=NULL,generated_at=NULL""",
            (*self.key, self.epoch, self.grant, self.basis, reason, self.now),
        )
        self.cached = _row(self.conn, self.key)
        if reason != "requested":
            _signal(self.conn, *self.key[:2])

    def enqueue(self, jobs: JobService, *, key: str | None = None) -> None:
        row, conn, project = self.cached, self.conn, self.key[0]
        if key:
            alias = "#mentor:" + digest([self.actor, self.epoch, key])
            replay = conn.execute(
                "SELECT job_id FROM ai_job_requests WHERE project_id=? AND key=?", (project, alias)
            ).fetchone()
            if replay and replay[0] != row["job_id"]:
                raise DomainError("idempotency_conflict", "Ключ связан с другим запросом.")
        case_id = effective_case_id(conn, project)
        if not row["job_id"] and not row["advice"]:
            if not (
                case_id
                and self.tasks
                and jobs.offline_dialogue
                and jobs.settings.case_ai_available()
            ):
                if key:
                    raise DomainError(
                        "ai_unavailable", "Доступны рабочие показатели без выводов Hako.", 503
                    )
                return
            job = jobs.queue_dialogue(conn, project, self.actor, _versions(row), jobs.clock())
            conn.execute(
                """UPDATE mentor_overviews SET job_id=? WHERE project_id=?
                   AND member_id=? AND scope_id=?""",
                (job, *self.key),
            )
            self.cached = row = _row(conn, self.key)
        if key and not replay and row["job_id"] and case_id:
            conn.execute(
                "INSERT INTO ai_job_requests VALUES(?,?,?,0,?)",
                (project, alias, case_id, row["job_id"]),
            )

    def view(self) -> dict:
        row = self.cached
        remaining = {
            k: max(0, int(datetime.fromisoformat(v).timestamp()) - self.now)
            for k, v in self.facts["deadlines"].items()
        }
        state = "available" if row["advice"] else "facts"
        if row["job_id"] and state == "facts":
            state = row["state"] if row["state"] in ("queued", "running") else "unavailable"
        return self.facts | {
            "remaining_seconds": remaining,
            "state": state,
            **{
                k: row[k]
                for k in ("basis", "revision", "reason", "prepared_at", "advice", "generated_at")
            },
        }


def refresh(
    conn: Connection, project: str, *, jobs: JobService | None = None, scheduled: bool = False
) -> None:
    if conn.execute("PRAGMA user_version").fetchone()[0] < 44:
        return
    old = {
        (m, s): j
        for m, s, j in conn.execute(
            "SELECT member_id,scope_id,job_id FROM mentor_overviews WHERE project_id=?", (project,)
        )
    }
    mentors = {m: p for m, p in sync_publish.roster(conn, project).items() if p[1] == "mentor"}
    if mentors and live_project(conn, project) and not project_completed(conn, project):
        work = verification_context(conn, project)
        now = int(time())
        for member, (actor, _, epoch, *_) in mentors.items():
            scopes = [t["id"] for t in work[2].values() if t["reviewer_membership_id"] == member]
            if governance_policy.team_mentor(conn, project, member, epoch, now):
                scopes.append(None)
            for task_id in scopes:
                review = Review(conn, project, actor, task_id, work=work, now=now)
                old.pop((member, task_id or ""), None)
                review.store("scheduled" if scheduled else "changed")
                if jobs is not None:
                    try:
                        review.enqueue(jobs)
                    except DomainError as exc:
                        if exc.code != "ai_unavailable":
                            raise
    for (member, scope), job in old.items():
        _retire(conn, job, int(time()))
        conn.execute(
            "DELETE FROM mentor_overviews WHERE project_id=? AND member_id=? AND scope_id=?",
            (project, member, scope),
        )


def _bound(conn, job):
    project = job["project_id"]
    info = json.loads(job["input"])["mentor_overview"]
    review = Review(conn, project, job["actor_id"], info["scope_id"] or None)
    row = review.cached
    if (
        project_completed(conn, project)
        or not row
        or row["job_id"] != job["id"]
        or row["basis"] != review.basis
        or _versions(row)["mentor_overview"] != info
    ):
        raise DomainError("context_changed", "Основание сводки изменилось.")
    return review


def versions(conn: Connection, job: Row) -> dict:
    return _versions(_bound(conn, job).cached)


def context(conn: Connection, job: Row) -> tuple[str, dict]:
    review = _bound(conn, job)
    facts = review.facts
    # Keep internal identities, authority, raw result bodies and blocker descriptions out.
    summary = {
        "purpose": "mentor_summary",
        "scope": "task" if review.key[2] else "team",
        "as_of": review.cached["prepared_at"],
        "deadlines": facts["deadlines"],
        "directions": facts["directions"],
        "confirmed_requirements": facts["confirmed_requirements"],
        "work": [{k: v for k, v in task.items() if k != "task_id"} for task in facts["work"]],
        "requirements": [
            {k: v for k, v in item.items() if k != "requirement_id"}
            for item in facts["requirements"] or []
        ],
    }
    projected = {
        "request": "Сделай краткую сводку для ментора. Отдели подтверждённое от заявлений. "
        "По рабочим фактам предложи, где и чем помочь. Без оценок личности. Верни только body.",
        "summary": summary,
    }
    return encode(projected), projected


def publish(conn: Connection, job: Row, result: dict) -> None:
    review = _bound(conn, job)
    conn.execute(
        "UPDATE mentor_overviews SET advice=?,generated_at=? WHERE job_id=?",
        (result["body"], review.now, job["id"]),
    )
    _signal(conn, *review.key[:2])
