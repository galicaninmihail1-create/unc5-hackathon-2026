"""Plan history, transactional approval and the working task snapshot."""

import json
from collections import defaultdict
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from datetime import datetime
from sqlite3 import Connection
from time import time
from uuid import UUID, uuid4

from backend.api.execution_models import (
    BlockerWrite,
    ProblemObservation,
    ResolveBlocker,
    TransitionWrite,
)
from backend.api.lobby_models import EventDetails
from backend.api.plan_models import ApprovePlan, DraftWrite, PlanContent, PlannedTask, PlanTask
from backend.api.result_models import EvidenceWrite, ResultWrite, ReviewWrite
from backend.api.verification_models import CriticalDecisionWrite
from backend.config import Settings
from backend.database.defense import project_completed
from backend.database.execution import identity_table
from backend.database.governance import own_project
from backend.database.launch import candidate_case_id, effective_case_id, participants
from backend.database.membership import active_role, record_event
from backend.database.mentor import review_source
from backend.database.planning import basis, decode_plan, plan_version
from backend.database.store import Database, Repository, encode
from backend.services import governance_policy, task_results
from backend.services.assignments import assign, assignment_view, assignments
from backend.services.auth import unauthenticated, user_for_session
from backend.services.coverage import accept_gaps
from backend.services.critical_review import (
    lookup_state,
    sign_review,
    signed_review,
    validate_signed,
)
from backend.services.errors import DomainError, not_found
from backend.services.hako_jobs import JobService, operation_state
from backend.services.hako_public import public_error
from backend.services.launch import check_version, requirements
from backend.services.plan_calendar import utc_now
from backend.services.plan_impact import task_impact
from backend.services.plan_validation import validate_plan
from backend.services.projects import new_record, now
from backend.services.task_execution import (
    MESSAGES,
    action_denial,
    add_blocker,
    authorized_action,
    availability_actions,
    effective_status,
    manual_blockers,
    observe_problem,
    project_execution,
    record_task_change,
    resolve_blocker,
    transition,
)


def require_lead(conn: Connection, project: str, actor: str) -> None:
    if active_role(conn, project, actor) != "teamlead":
        raise DomainError("forbidden", "Требуются полномочия тимлида.", 403)


def _require_basis(conn: Connection, project: str) -> dict:
    current = basis(conn, project)
    if current is None:
        raise DomainError("planning_prerequisites", "Утвердите актуальный паспорт проекта.")
    return current


def _validate(
    conn: Connection, project: str, current: dict, plan: PlanContent, as_of: datetime | None
) -> dict:
    return validate_plan(
        plan,
        participants(conn, project),
        requirements(conn, project, current),
        EventDetails.model_validate(current["event"]),
        mentor_reviewers=frozenset(current["mentor_reviewer_ids"]),
        requirements_revision_id=current["requirements_id"],
        as_of=as_of,
        own=own_project(conn, project),
    )


def _current_version(head: dict | None) -> int:
    return head["version"] if head else 0


def _insert(
    conn: Connection,
    project: str,
    actor: str,
    current: dict,
    version: int,
    data: dict,
    validation: dict,
    reason: str,
    source: str,
    *,
    draft_id: str | None = None,
    risk_reason: str | None = None,
) -> dict:
    id_ = str(uuid4())
    conn.execute(
        """INSERT INTO plan_versions
           (id,project_id,passport_id,version,state,draft_id,author_id,created_at,
            reason,basis,data,validation,risk_reason,source)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            id_,
            project,
            current["passport_id"],
            version,
            "approved" if draft_id else "draft",
            draft_id,
            actor,
            now(),
            reason,
            encode(current),
            encode(data),
            encode(validation),
            risk_reason,
            source,
        ),
    )
    return plan_version(conn, project, id_=id_)


def write_draft(
    conn: Connection,
    project: str,
    actor: str,
    body: DraftWrite,
    *,
    as_of: datetime,
    source: str = "manual",
    replace_draft: bool = False,
) -> dict:
    governance_policy.require_preparation(conn, project, actor)
    head = plan_version(conn, project)
    if head and head["state"] == "approved":
        raise DomainError("working_plan_exists", "Рабочий план уже утверждён.")
    check_version(body.expected_version, _current_version(head))
    if head and head["source"] == "manual" and source == "hako" and not replace_draft:
        raise DomainError("replace_draft_required", "Подтвердите замену ручного черновика.")
    current = _require_basis(conn, project)
    if current["passport_id"] != str(body.passport_id):
        raise DomainError("plan_stale", "Выберите актуальный утверждённый паспорт.")
    return _insert(
        conn,
        project,
        actor,
        current,
        _current_version(head) + 1,
        body.plan.model_dump(mode="json"),
        _validate(conn, project, current, body.plan, as_of),
        body.reason,
        source,
    )


def _task_record(task: PlanTask, project: str, author: str) -> dict:
    data = task.model_dump(
        mode="json",
        exclude={
            "local_id",
            "assignee_membership_id",
            "additional_assignee_membership_ids",
            "depends_on",
            "milestone_id",
        },
    )
    start = task.planned_start or min((part.start for part in task.work_intervals), default=None)
    end = task.planned_end or max((part.end for part in task.work_intervals), default=None)
    data.update(
        planned_start=start.isoformat() if start else None,
        planned_end=end.isoformat() if end else None,
        status="todo",
        version=1,
        sprint_id=None,
        story_id=None,
        assignee=None,
        history=[
            {
                "kind": "created",
                "actor_id": author,
                "at": now(),
                "version": 1,
                "new_work_status": "todo",
            }
        ],
    )
    return new_record(data, project)


def _materialize(
    repo: Repository, project: str, actor: str, plan_id: str, content: PlanContent
) -> None:
    conn = repo.connection
    milestones = {point.local_id: str(uuid4()) for point in content.milestones}
    conn.executemany(
        "INSERT INTO plan_milestones VALUES (?,?,?,?,?)",
        (
            (
                milestones[point.local_id],
                project,
                plan_id,
                point.local_id,
                point.model_dump_json(exclude={"local_id"}),
            )
            for point in content.milestones
        ),
    )
    tasks = {}
    for task in content.tasks:
        record = _task_record(task, project, actor)
        repo.save("tasks", record)
        tasks[task.local_id] = record["id"]
        conn.execute(
            "INSERT INTO plan_tasks VALUES (?,?,?,?,?)",
            (record["id"], project, plan_id, task.local_id, milestones.get(task.milestone_id)),
        )
        assign(conn, project, actor, record["id"], str(task.assignee_membership_id), 0)
        conn.executemany(
            """INSERT INTO task_collaborators(project_id,plan_id,task_id,membership_id)
               VALUES (?,?,?,?)""",
            (
                (project, plan_id, record["id"], str(member))
                for member in task.additional_assignee_membership_ids
            ),
        )
    conn.executemany(
        "INSERT INTO task_dependencies VALUES (?,?,?,?)",
        (
            (tasks[task.local_id], tasks[parent], project, plan_id)
            for task in content.tasks
            for parent in task.depends_on
        ),
    )
    record_event(conn, project, actor, "plan_approved", plan_id=plan_id, task_count=len(tasks))


def _working_tasks(conn: Connection, project: str) -> list[dict]:
    links = assignments(conn, project)
    dependencies = defaultdict(list)
    for task_id, parent in conn.execute(
        """SELECT task_id,prerequisite_id FROM task_dependencies WHERE project_id=?
           ORDER BY prerequisite_id""",
        (project,),
    ):
        dependencies[task_id].append(parent)
    collaborators, ended_collaborators = defaultdict(list), defaultdict(list)
    for task_id, member, ended_at, state, role in conn.execute(
        """SELECT c.task_id,c.membership_id,c.ended_at,m.state,m.role FROM task_collaborators c
           JOIN project_memberships m ON m.id=c.membership_id AND m.project_id=c.project_id
           WHERE c.project_id=? ORDER BY c.rowid""",
        (project,),
    ):
        if ended_at or state != "active" or role not in {"teamlead", "member"}:
            ended_collaborators[task_id].append(member)
        else:
            collaborators[task_id].append(member)
    reviewers = {
        task: (member, rev)
        for task, member, rev in conn.execute(
            f"SELECT task_id,member_id,revision FROM {review_source(conn)} WHERE project_id=?",
            (project,),
        )
    }
    tasks = []
    for raw, plan_id, local_id, point in conn.execute(
        """SELECT t.data,p.plan_id,p.local_id,p.milestone_id
           FROM plan_tasks p JOIN tasks t ON t.id=p.task_id AND t.project_id=p.project_id
           WHERE p.project_id=? ORDER BY t.rowid""",
        (project,),
    ):
        task = json.loads(raw)
        reviewer, revision = reviewers.get(task["id"], (None, 0))
        task["reviewer_unavailable"] = bool(
            not reviewer
            and (
                task["reviewer_membership_id"]
                or any(e["kind"] == "reviewer_changed" for e in task["history"])
            )
        )
        task["reviewer_membership_id"], task["reviewer_revision"] = reviewer, revision
        task = assignment_view(task, links.get(task["id"])) | {
            "local_id": local_id,
            "plan_id": plan_id,
            "milestone_id": point,
            "original_assignee_membership_id": (links.get(task["id"]) or (None,))[0],
            "depends_on": dependencies[task["id"]],
            "additional_assignee_membership_ids": collaborators[task["id"]],
            "ended_additional_assignee_membership_ids": ended_collaborators[task["id"]],
        }
        tasks.append(
            {k: v for k, v in task.items() if k not in {"sprint_id", "story_id", "assignee"}}
        )
    return tasks


def _review_tasks(conn: Connection, project: str, approved: dict, current: dict | None):
    tasks = _working_tasks(conn, project)
    impact = task_impact(conn, project, approved, tasks, approved["basis"] != current)
    for task in tasks:
        task["impact"] = impact["tasks"][task["id"]]
    req_row = conn.execute(
        """SELECT id,case_version_id FROM requirement_revisions
           WHERE project_id=? AND kind='approved' ORDER BY draft_version DESC LIMIT 1""",
        (project,),
    ).fetchone()
    req_id, case_id = req_row if req_row else (None, None)
    basis_ids = {
        "requirements_id": req_id,
        "case_version_id": case_id,
        "passport_id": (current or approved["basis"]).get("passport_id"),
    }
    for task in tasks:
        task["approved_team_size"] = len(approved["basis"].get("skill_revisions", {}))
    project_execution(
        conn,
        project,
        tasks,
        requirements(conn, project, {"requirements_id": req_id}) if req_id else {},
        basis_ids,
    )
    return tasks, impact


def _public_task(task: dict, restricted: bool = False) -> dict:
    internal = {
        "reviewer_revision",
        "reviewer_unavailable",
        "current_result",
        "team_size_for_review",
        "result_basis",
        "result_context",
        "approved_team_size",
        "result_parent_versions",
        "result_requirement_basis",
        "joint_milestone_ready",
        "result_contributors",
        "original_assignee_membership_id",
    }
    public = {key: value for key, value in task.items() if key not in internal}
    if restricted:
        public.pop("result", None)
        public["history"] = _visible_history(task["history"], restricted=True)
    return public


def _review_blocker(blocker: dict, visible: set[str]) -> dict:
    if blocker.get("related_task_id") not in visible:
        return blocker | {"related_task_id": None, "prerequisite_status": None}
    return blocker


def _review_history(history: list[dict], visible: set[str]) -> list[dict]:
    return [
        event
        | {
            "links": [
                link
                for link in event.get("links", [])
                if link["kind"] not in {"related_task", "dependent_task"} or link["id"] in visible
            ]
        }
        for event in history
    ]


def _review_card(card: dict, visible: set[str]) -> dict:
    """Project both current reads and previously recorded write receipts."""
    if card["id"] not in visible:
        raise not_found("Задача рабочего плана")
    execution = card["execution"]
    for field in ("depends_on", "unmet_dependency_ids"):
        card[field] = [ref for ref in card[field] if ref in visible]
    card["milestone_id"] = None
    card["history"] = _review_history(card["history"], visible)
    card["execution"] = execution | {
        "downstream_task_ids": [ref for ref in execution["downstream_task_ids"] if ref in visible],
        "blockers": [_review_blocker(b, visible) for b in execution["blockers"]],
    }
    for detail in (*card["impact"]["reasons"], *card.get("actions", {}).values()):
        if detail.get("dependency_id") not in visible:
            detail.pop("dependency_id", None)
        detail.pop("requirement_ids", None)
    return card


def _assigned_reviews(conn: Connection, project: str, member: str) -> set[str]:
    return {
        row[0]
        for row in conn.execute(
            f"SELECT task_id FROM {review_source(conn)} WHERE project_id=? AND member_id=?",
            (project, member),
        )
    }


def _mentor_plan(tasks: list[dict], member: str, team: bool) -> dict:
    assigned = {task["id"] for task in tasks if task["reviewer_membership_id"] == member}
    cards = [
        _public_task(task, task["id"] not in assigned)
        if team
        else _review_card(_public_task(task), assigned)
        for task in tasks
        if team or task["id"] in assigned
    ]
    # Raw plan versions contain other members' skills and availability.
    return {
        "ready_for_planning": False,
        "passport_id": None,
        "candidate_case_version_id": None,
        "effective_case_version_id": None,
        "draft": None,
        "approved": None,
        "validation_status": "not_validated",
        "generation": {"state": "not_requested", "job_id": None},
        "needs_review": False,
        "impact": None,
        "ready_for_execution": False,
        "task_count": len(cards),
        "tasks": cards,
        "milestones": [],
        "validation": None,
    }


def _visible_history(history: list[dict], *, restricted: bool) -> list[dict]:
    if not restricted:
        return history
    return [
        event
        for event in history
        if not any(
            link["kind"] in {"result", "review", "evidence", "critical_review"}
            for link in event.get("links", [])
        )
    ]


def _working_milestones(
    conn: Connection, project: str, plan_id: str, tasks: list[dict]
) -> list[dict]:
    from backend.services.milestone_verification import point_state
    from backend.services.verification import latest_decisions, requirements_for_verification

    _, reqs = requirements_for_verification(conn, project)
    by_id = {task["id"]: task for task in tasks}
    latest = latest_decisions(conn, project)
    points = []
    for id_, local_id, raw in conn.execute(
        "SELECT id,local_id,data FROM plan_milestones WHERE plan_id=? ORDER BY rowid",
        (plan_id,),
    ):
        point = json.loads(raw) | {"id": id_, "local_id": local_id}
        view = point_state(conn, project, point | {"plan_id": plan_id}, reqs, by_id, latest)
        points.append(
            point
            | {
                "task_ids": [task["id"] for task in tasks if task["milestone_id"] == id_],
                "verification_state": view["state"],
                "verification_version": view["version"],
            }
        )
    return points


def _compare(base: dict, target: dict) -> dict:
    diff = {"base_version_id": base["id"], "target_version_id": target["id"]}
    for field in ("tasks", "milestones"):
        before = defaultdict(list)
        after = defaultdict(list)
        for item in base["data"][field]:
            before[item["local_id"]].append(item)
        for item in target["data"][field]:
            after[item["local_id"]].append(item)
        changed = {}
        for key in sorted(before.keys() & after.keys()):
            prior, current = before[key], after[key]
            if prior == current:
                continue
            if len(prior) != 1 or len(current) != 1:
                changed[key] = ["occurrences"]
            else:
                changed[key] = sorted(
                    name
                    for name in prior[0].keys() | current[0].keys()
                    if prior[0].get(name) != current[0].get(name)
                )
        diff[field] = {
            "added": sorted(after.keys() - before.keys()),
            "removed": sorted(before.keys() - after.keys()),
            "changed": changed,
        }
    diff["reservations_changed"] = base["data"]["reservations"] != target["data"]["reservations"]
    diff["basis_changed"] = base["basis"] != target["basis"]
    return diff


class PlanningService:
    def __init__(
        self,
        database: Database,
        clock: Callable[[], datetime] = utc_now,
        *,
        settings: Settings,
    ) -> None:
        self.settings = settings
        self.database, self.clock = database, clock

    def save(self, project: str, actor: str, body: DraftWrite) -> dict:
        with self.database.transaction(write=True) as repo:
            return write_draft(repo.connection, project, actor, body, as_of=self.clock())

    def validate(self, project: str, actor: str, expected: int) -> dict:
        with self.database.transaction() as repo:
            conn = repo.connection
            governance_policy.require_preparation(conn, project, actor)
            draft = plan_version(conn, project, state="draft")
            if draft is None:
                raise not_found("Черновик плана")
            check_version(expected, draft["version"])
            current = basis(conn, project)
            if draft["basis"] != current:
                raise DomainError("plan_stale", "Обновите черновик по актуальным входным данным.")
            return _validate(
                conn, project, current, PlanContent.model_validate(draft["data"]), self.clock()
            )

    def approve(
        self,
        project: str,
        actor: str,
        key: str,
        body: ApprovePlan,
        *,
        governance_repo: Repository | None = None,
    ) -> dict:
        transaction = (
            nullcontext(governance_repo)
            if governance_repo
            else self.database.transaction(write=True)
        )
        with transaction as repo:
            conn = repo.connection
            if governance_repo is None:
                require_lead(conn, project, actor)
                governance_policy.require_direct(conn, project, actor)
            payload = body.model_dump_json(
                exclude=set() if body.accepted_gap_ids else {"accepted_gap_ids"}
            )
            replay = conn.execute(
                "SELECT input,plan_id FROM plan_approval_requests WHERE project_id=? AND key=?",
                (project, key),
            ).fetchone()
            if replay:
                if replay[0] != payload:
                    raise DomainError("idempotency_conflict", "Ключ использован в другом запросе.")
                return plan_version(conn, project, id_=replay[1])
            approved = plan_version(conn, project, state="approved")
            draft = plan_version(conn, project, state="draft")
            if approved:
                if (
                    not draft
                    or approved["draft_id"] != draft["id"]
                    or body.expected_version != draft["version"]
                ):
                    raise DomainError("working_plan_exists", "Рабочий план уже утверждён.")
            else:
                if draft is None:
                    raise not_found("Черновик плана")
                check_version(body.expected_version, draft["version"])
                current = basis(conn, project)
                if draft["basis"] != current:
                    raise DomainError("plan_stale", "Состав, паспорт или доступность изменились.")
                content = PlanContent.model_validate(draft["data"])
                at = self.clock()
                validation = _validate(conn, project, current, content, at)
                if validation["errors"]:
                    raise DomainError("plan_invalid", "Исправьте блокирующие ошибки плана.")
                if validation["warnings"] and not body.accepted_risk_reason:
                    raise DomainError(
                        "plan_risk_reason_required", "Укажите причину принятия рисков."
                    )
                validation["coverage_gaps"] = accept_gaps(
                    validation["coverage_gaps"],
                    body.accepted_gap_ids,
                    draft,
                    actor,
                    body.reason,
                    at,
                )
                approved = _insert(
                    conn,
                    project,
                    actor,
                    current,
                    draft["version"] + 1,
                    draft["data"],
                    validation,
                    body.reason,
                    draft["source"],
                    draft_id=draft["id"],
                    risk_reason=body.accepted_risk_reason,
                )
                _materialize(repo, project, actor, approved["id"], content)
            conn.execute(
                "INSERT INTO plan_approval_requests VALUES (?,?,?,?)",
                (project, key, payload, approved["id"]),
            )
            return approved

    def change_reviewer(self, repo: Repository, project: str, actor: str, payload: dict) -> str:
        conn = repo.connection
        task_id, target = payload["task_id"], payload["reviewer_membership_id"]
        task = _require_working_task(conn, project, task_id)
        if task["version"] != payload["expected_version"]:
            raise DomainError("version_conflict", "Обновите версию задачи.")
        previous = task["reviewer_membership_id"]
        if previous == target:
            raise DomainError("version_conflict", "Назначение уже изменилось.")
        if target and not task_results.independent_reviewer(
            task | {"reviewer_membership_id": target}, target, task["current_result"]
        ):
            raise DomainError(
                "independent_reviewer_required", "Проверяющий не должен быть исполнителем."
            )
        record = repo.get("tasks", task_id)
        record["reviewer_membership_id"] = target
        record_task_change(
            repo,
            record,
            actor,
            "reviewer_changed",
            now(),
            previous_work_status=record["status"],
            reason=payload["reason"],
            links=[{"kind": "membership", "id": m} for m in (previous, target) if m],
        )
        if previous:
            conn.execute(
                """DELETE FROM notifications WHERE project_id=? AND membership_id=?
                   AND task_id=? AND kind='review_requested'""",
                (project, previous, task_id),
            )
        conn.execute(
            """UPDATE ai_jobs SET state='stale',error_code='context_changed',finished_at=?,
               lease_until=NULL,attempt_token=NULL WHERE project_id=? AND operation='result_review'
               AND json_extract(input,'$.task_id')=? AND state IN ('queued','running')""",
            (time(), project, task_id),
        )
        return task_id

    def reassign(
        self, repo: Repository, project: str, actor: str, payload: dict, decision_id: str
    ) -> str:
        conn = repo.connection
        task_id, target = payload["task_id"], payload["recipient_id"]
        task = _require_working_task(conn, project, task_id)
        if task["version"] != payload["expected_version"]:
            raise DomainError("version_conflict", "Обновите версию задачи.")
        status = task["execution"]["work_status"]
        if (
            target == task["reviewer_membership_id"]
            or target in task["additional_assignee_membership_ids"]
        ):
            raise DomainError(
                "invalid_assignee", "Сохраните независимость и уникальность назначения."
            )
        if status not in {"todo", "in_progress", "deferred"}:
            raise DomainError("invalid_transition", "Назначение для текущего статуса недоступно.")
        row = conn.execute(
            "SELECT version FROM task_assignments WHERE task_id=?", (task_id,)
        ).fetchone()
        assign(
            conn,
            project,
            actor,
            task_id,
            target,
            row[0] if row else 0,
            governance_decision=decision_id,
        )
        record_task_change(
            repo,
            repo.get("tasks", task_id),
            actor,
            "responsibility_changed",
            now(),
            previous_work_status=status,
            reason=payload["reason"],
            links=[{"kind": "membership", "id": target}],
            previous_status=task["status"],
            new_status=task["status"],
        )
        return task_id

    def reschedule(self, repo: Repository, project: str, actor: str, payload: dict) -> str:
        conn = repo.connection
        task_id = payload["task_id"]
        task = _require_working_task(conn, project, task_id)
        if task["version"] != payload["expected_version"]:
            raise DomainError("version_conflict", "Обновите версию задачи.")
        status = task["execution"]["work_status"]
        if status not in {"todo", "deferred"}:
            raise DomainError("invalid_transition", "Календарь текущей задачи уже зафиксирован.")
        approved = plan_version(conn, project, state="approved")
        current = _require_basis(conn, project)
        if approved["basis"] != current:
            raise DomainError("plan_stale", "Сначала актуализируйте основания плана.")

        calendar_fields = ("planned_start", "planned_end", "deadline", "work_intervals")
        patch = {key: payload[key] for key in calendar_fields}
        from backend.services import replanning

        _, _, _, plan, _ = replanning._live(conn, project)
        live = {
            item["local_id"]: item
            for item in _working_tasks(conn, project)
            if item["plan_id"] == approved["id"]
        }
        for item in plan["tasks"]:
            stored = live[item["local_id"]]
            item.update({key: stored.get(key) for key in calendar_fields})
            if assignee := stored["assignee_membership_id"]:
                item["assignee_membership_id"] = assignee
        original = PlanContent.model_validate(plan)
        candidate = next(item for item in plan["tasks"] if item["local_id"] == task["local_id"])
        candidate.update(patch)
        modified = PlanContent.model_validate(plan)
        selected = next(item for item in modified.tasks if item.local_id == task["local_id"])
        start = selected.planned_start or min(
            (part.start for part in selected.work_intervals), default=None
        )
        if start is not None and start < self.clock():
            raise DomainError("calendar_in_past", "Выберите будущее рабочее окно.")

        before = _validate(conn, project, current, original, None)
        after = _validate(conn, project, current, modified, None)
        known_errors = {encode(error) for error in before["errors"]}
        if any(
            error.get("task_id") == selected.local_id or encode(error) not in known_errors
            for error in after["errors"]
        ):
            raise DomainError(
                "calendar_replan_invalid", "Расписание несовместимо с рабочим планом."
            )
        end = selected.planned_end or max(
            (part.end for part in selected.work_intervals), default=None
        )
        record = repo.get("tasks", task_id)
        record.update(patch)
        record.update(
            planned_start=start.isoformat() if start else None,
            planned_end=end.isoformat() if end else None,
        )
        record_task_change(
            repo,
            record,
            actor,
            "calendar_replanned",
            now(),
            previous_work_status=status,
            reason=payload["reason"],
            links=[],
            previous_status=task["status"],
            new_status=task["status"],
        )
        return task_id

    def versions(self, project: str, limit: int, offset: int) -> list[dict]:
        with self.database.transaction() as repo:
            if governance_policy.mentor_scope(repo.connection, project):
                return []
            cursor = repo.connection.execute(
                """SELECT * FROM plan_versions WHERE project_id=?
                   ORDER BY version DESC LIMIT ? OFFSET ?""",
                (project, limit, offset),
            )
            return [
                {
                    k: v
                    for k, v in decode_plan(cursor, row).items()
                    if k not in {"data", "validation"}
                }
                for row in cursor
            ]

    def version(self, project: str, id_: str, compare_to: str | None = None) -> dict:
        with self.database.transaction() as repo:
            if governance_policy.mentor_scope(repo.connection, project):
                raise not_found("Версия плана")
            result = plan_version(repo.connection, project, id_=id_)
            if not result:
                raise not_found("Версия плана")
            if compare_to:
                base = plan_version(repo.connection, project, id_=compare_to)
                if base is None:
                    raise not_found("Версия для сравнения")
                result["comparison"] = _compare(base, result)
            return result

    def state(self, project: str, settings: Settings, actor: str | None = None) -> dict:
        with self.database.transaction() as repo:
            conn = repo.connection
            mentor = governance_policy.mentor_scope(conn, project, actor)
            current = basis(conn, project)
            draft = plan_version(conn, project, state="draft")
            approved = plan_version(conn, project, state="approved")
            visible = approved or draft
            needs_review = bool(visible and visible["basis"] != current)
            tasks, impact = (
                _review_tasks(conn, project, approved, current) if approved else ([], None)
            )
            if mentor:
                result = _mentor_plan(
                    tasks,
                    mentor.member,
                    mentor.team or bool({"responsibility", "replan", "plan"} & mentor.actions),
                )
                if (
                    draft
                    and "plan" in mentor.actions
                    and (not approved or draft["version"] > approved["version"])
                ):
                    # A human approving the proposed plan can see the proposal,
                    # never the underlying individual skill and availability records.
                    stale = draft["basis"] != current
                    draft["basis"]["skill_revisions"] = {}
                    draft["validation"]["workload"] = []
                    result.update(
                        draft=draft,
                        needs_review=stale,
                        validation_status="stale" if stale else draft["validation"]["status"],
                    )
                return result
            needs_review = needs_review or bool(impact and impact["needs_review"])
            validation = visible["validation"] if visible else None
            if approved and current and not needs_review:
                from backend.services import replanning

                if replanning.latest(conn, project)[0]:
                    _, _, _, live, _ = replanning._live(conn, project)
                    validation = _validate(
                        conn, project, current, PlanContent.model_validate(live), None
                    )
            return {
                "ready_for_planning": current is not None,
                "passport_id": current["passport_id"] if current else None,
                "candidate_case_version_id": candidate_case_id(conn, project),
                "effective_case_version_id": effective_case_id(conn, project),
                "draft": draft,
                "approved": approved,
                "validation_status": "stale"
                if needs_review
                else (validation["status"] if validation else "not_validated"),
                "generation": operation_state(conn, project, "plan_generation", settings),
                "needs_review": needs_review,
                "impact": impact,
                "ready_for_execution": bool(approved and not needs_review),
                "task_count": len(tasks)
                if approved
                else (len(draft["data"]["tasks"]) if draft else 0),
                "tasks": [_public_task(task) for task in tasks],
                "milestones": _working_milestones(conn, project, approved["id"], tasks)
                if approved
                else [],
                "validation": validation,
            }

    def my_tasks(self, project: str, actor: str) -> list[dict]:
        with self.database.transaction() as repo:
            conn = repo.connection
            member, role = _acting_member(conn, project, actor)
            if role == "mentor":
                raise DomainError(
                    "forbidden", "Список назначений доступен участникам команды.", 403
                )
            approved = plan_version(conn, project, state="approved")
            if not approved:
                return []
            tasks, _ = _review_tasks(conn, project, approved, basis(conn, project))
            return [
                _public_task(task)
                for task in tasks
                if task["assignee_membership_id"] == member
                or member in task["additional_assignee_membership_ids"]
            ]

    def task(self, project: str, actor: str, task_id: str) -> dict:
        with self.database.transaction() as repo:
            conn = repo.connection
            member, role = _acting_member(conn, project, actor)
            task = _require_working_task(conn, project, task_id)
            actions = working_actions(conn, project, task, member, role, self.settings)
            card = _public_task(
                task, role == "mentor" and task["reviewer_membership_id"] != member
            ) | {"actions": actions}
            mentor = (
                governance_policy.mentor_scope(conn, project, actor) if role == "mentor" else None
            )
            if mentor and not mentor.team:
                return _review_card(card, _assigned_reviews(conn, project, member))
            return card

    def blockers(self, project: str, actor: str, task_id: str) -> list[dict]:
        with self.database.transaction() as repo:
            conn = repo.connection
            mentor = governance_policy.mentor_scope(conn, project, actor)
            task = _require_working_task(conn, project, task_id)
            if mentor and not mentor.team and task["reviewer_membership_id"] != mentor.member:
                raise not_found("Задача рабочего плана")
            manual = manual_blockers(conn, project, task_id=task_id, active_only=False)
            blockers = manual + [
                blocker
                for blocker in task["execution"]["blockers"]
                if blocker["source"] == "server"
            ]
            if mentor and not mentor.team:
                visible = _assigned_reviews(conn, project, mentor.member)
                return [_review_blocker(b, visible) for b in blockers]
            return blockers

    def problem_episode(self, project: str, actor: str, task_id: str, episode: str) -> dict:
        with self.database.transaction() as repo:
            conn = repo.connection
            governance_policy.require_team_view(conn, project, actor)
            task = _require_working_task(conn, project, task_id)
            identity = identity_table(conn, project)
            row = conn.execute(
                f"""SELECT i.canonical_id,i.episode_id,r.previous_id,NOT EXISTS (
                       SELECT 1 FROM {identity} alias JOIN task_blockers b2 ON b2.id=alias.id
                       WHERE alias.project_id=b.project_id AND alias.episode_id=i.episode_id
                       AND b2.resolved_at IS NULL
                   ) FROM task_blockers b JOIN {identity} i ON i.id=b.id
                   LEFT JOIN problem_recurrences r ON r.episode_id=i.episode_id
                   WHERE b.id=? AND b.project_id=? AND b.task_id=? AND b.plan_id=?""",
                (episode, project, task_id, task["plan_id"]),
            ).fetchone()
            if row is None:
                raise not_found("Рабочая проблема")
            return {
                "episode_id": row[1],
                "canonical_id": row[0],
                "previous_id": row[2],
                "resolved": bool(row[3]),
            }

    def direction_evidence(self, project: str, actor: str, token: str | None) -> list[dict]:
        with self.database.transaction() as repo:
            conn = repo.connection
            if user_for_session(conn, token).id != actor:
                raise unauthenticated()
            member, role = _acting_member(conn, project, actor)
            plan = plan_version(conn, project, state="approved")
            if role == "mentor" or plan is None:
                return []
            tasks, _ = _review_tasks(conn, project, plan, basis(conn, project))
            return confirmed_directions(conn, tasks, member)

    def mentor_summary(
        self,
        project: str,
        actor: str,
        task_id: str | None,
        token: str,
        *,
        jobs: JobService | None = None,
        expected_basis: str | None = None,
        key: str | None = None,
    ) -> dict:
        from backend.services import mentor_overview

        with self.database.transaction(write=True) as repo:
            conn = repo.connection
            if user_for_session(conn, token).id != actor:
                raise unauthenticated()
            review = mentor_overview.Review(conn, project, actor, task_id)
            actions = []
            if task_id is not None:
                task = review.tasks[0]
                if task["execution"]["work_status"] == "review" and task["current_result"]:
                    actions = [
                        action
                        for action in ("record_review", "record_critical_review")
                        if authorized_action(task, review.key[1], "mentor", action)
                    ]
            view = self._mentor_projection(review.tasks, "task" if task_id else "team", actions)
            if project_completed(conn, project):
                if jobs:
                    raise DomainError("project_completed", "Рабочий этап проекта завершён.")
                return view
            if jobs and review.basis != expected_basis:
                raise DomainError("context_changed", "Основание сводки изменилось.")
            review.store("requested")
            if jobs:
                review.enqueue(jobs, key=key)
            return view | {"overview": review.view()}

    @staticmethod
    def _mentor_projection(tasks: list[dict], scope: str, actions: list[str]) -> dict:
        return {
            "scope": scope,
            "items": [
                {key: task[key] for key in ("title", "expected_result", "status", "version")}
                | {"task_id": task["id"]}
                for task in tasks
            ],
            "source_refs": [
                {
                    "task_id": task["id"],
                    "version": task["version"],
                    "criterion_ids": [criterion["id"] for criterion in task["criteria"]],
                }
                for task in tasks
            ],
            "allowed_actions": actions,
        }

    def history(
        self, project: str, actor: str, task_id: str, limit: int, offset: int
    ) -> list[dict]:
        with self.database.transaction() as repo:
            conn = repo.connection
            mentor = governance_policy.mentor_scope(conn, project, actor)
            assigned = _assigned_reviews(conn, project, mentor.member) if mentor else set()
            if mentor and not mentor.team and task_id not in assigned:
                return []
            row = conn.execute(
                """SELECT t.data FROM plan_tasks p JOIN tasks t ON t.id=p.task_id
                   WHERE p.project_id=? AND p.task_id=?""",
                (project, task_id),
            ).fetchone()
            if row is None:
                raise not_found("Задача рабочего плана")
            task = json.loads(row[0])
            history = _visible_history(
                task["history"],
                restricted=bool(mentor and task_id not in assigned),
            )
            if mentor and not mentor.team:
                history = _review_history(history, assigned)
            return list(reversed(history))[offset : offset + limit]

    @contextmanager
    def result_access(
        self,
        project: str,
        actor: str,
        *,
        task_id: str | None = None,
        revision_id: str | None = None,
        download: bool = False,
    ) -> Iterator[tuple]:
        with self.database.transaction(write=download) as repo:
            conn = repo.connection
            member, role = _acting_member(conn, project, actor)
            revision = (
                task_results.revision_for(conn, project, revision_id) if revision_id else None
            )
            task = _require_working_task(conn, project, task_id or revision["task_id"])
            if role == "mentor" and task["reviewer_membership_id"] != member:
                raise not_found("Редакция результата")
            yield conn, task, revision, member, role

    def result_revisions(
        self,
        project: str,
        actor: str,
        task_id: str,
        limit: int,
        offset: int,
    ) -> list[dict]:
        with self.result_access(project, actor, task_id=task_id) as (conn, task, _, _, _):
            items = task_results.rows(
                conn,
                """SELECT * FROM task_result_revisions WHERE project_id=? AND task_id=?
                         ORDER BY version DESC LIMIT ? OFFSET ?""",
                (project, task_id, limit, offset),
            )
            return [task_results.detail_with_reviews(conn, task, item) for item in items]

    def result_revision(self, project: str, actor: str, revision_id: str) -> dict:
        with self.result_access(project, actor, revision_id=revision_id) as (
            conn,
            task,
            item,
            _,
            _,
        ):
            return task_results.detail_with_reviews(conn, task, item)

    def result_reviews(
        self,
        project: str,
        actor: str,
        revision_id: str,
        limit: int,
        offset: int,
    ) -> list[dict]:
        with self.result_access(project, actor, revision_id=revision_id) as (
            conn,
            task,
            item,
            _,
            _,
        ):
            return task_results.review_views(conn, task, item, limit, offset)

    def result_evidence(
        self,
        project: str,
        actor: str,
        revision_id: str,
        limit: int,
        offset: int,
    ) -> list[dict]:
        with self.result_access(project, actor, revision_id=revision_id) as (
            conn,
            task,
            item,
            _,
            _,
        ):
            return task_results.evidence_views(conn, task, item, limit, offset)

    def result_file(
        self, project: str, actor: str, revision_id: str, evidence_id: str, token: str | None
    ) -> tuple:
        with self.result_access(project, actor, revision_id=revision_id, download=True) as scope:
            conn = scope[0]
            if user_for_session(conn, token).id != actor:
                raise unauthenticated()
            row = conn.execute(
                """SELECT material,content FROM task_result_evidence
                   WHERE project_id=? AND revision_id=? AND id=? AND content IS NOT NULL""",
                (project, revision_id, evidence_id),
            ).fetchone()
            if row is None:
                raise not_found("Вложение")
            return json.loads(row[0]), row[1]

    def critical_review_state(self, project: str, actor: str, revision_id: str) -> dict:
        with self.result_access(project, actor, revision_id=revision_id) as (conn, card, _, _, _):
            if card["priority"] != "critical":
                raise not_found("Критическая редакция результата")
            state = lookup_state(conn, project, revision_id, self.settings, time())
            state["error_code"] = (
                "context_changed"
                if state["state"] == "stale"
                else public_error(state.get("error_code"))
                if state["state"] in {"unavailable", "invalid"}
                else None
            )
            if signed := signed_review(conn, project, revision_id):
                decision = signed["decision"]
                state["human_decision"] = {
                    "id": signed["id"],
                    "actor_id": signed["actor_id"],
                    "created_at": signed["created_at"],
                    "decision": {
                        key: decision[key]
                        for key in (
                            "proposal_id",
                            "addressed_findings",
                            "manual_reason",
                            "limitations",
                            "ai_state",
                            "independent_ai_review",
                            "independent_human_review",
                        )
                        if key in decision
                    }
                    | {"ai_error_code": public_error(decision.get("ai_error_code"))},
                }
            return state

    def check_result_upload(self, project: str, actor: str, revision_id: str) -> None:
        with self.result_access(project, actor, revision_id=revision_id) as (
            _,
            task,
            _,
            member,
            role,
        ):
            if not authorized_action(task, member, role, "add_evidence"):
                raise DomainError("forbidden", MESSAGES["forbidden"], 403)

    def change_task(
        self,
        project: str,
        actor: str,
        task_id: str | None,
        command: TransitionWrite
        | BlockerWrite
        | ProblemObservation
        | ResolveBlocker
        | ResultWrite
        | EvidenceWrite
        | ReviewWrite
        | CriticalDecisionWrite,
        key: str | None,
        token: str | None,
        *,
        blocker_id: str | None = None,
        revision_id: str | None = None,
        file: tuple[dict, bytes] | None = None,
        request_scope: str | None = None,
        verify_source: Callable[[Connection], None] | None = None,
    ) -> dict:
        if isinstance(command, TransitionWrite):
            action = command.action
        elif isinstance(command, BlockerWrite | ProblemObservation):
            action = "add_blocker"
        elif isinstance(command, ResolveBlocker):
            action = "resolve_blocker"
        elif isinstance(command, ResultWrite):
            action = "create_result"
        elif isinstance(command, EvidenceWrite):
            action = "add_evidence"
        elif isinstance(command, ReviewWrite):
            action = "record_review"
        else:
            action = "record_critical_review"
        payload = encode(
            {
                "action": action,
                "blocker_id": blocker_id,
                **({"revision_id": revision_id} if revision_id else {}),
                **({"file": file[0]} if file else {}),
                **({"source": request_scope} if request_scope else {}),
                **command.model_dump(mode="json", exclude={"action"}, exclude_none=True),
            }
        )
        with self.database.transaction(write=True) as repo:
            conn = repo.connection
            if user_for_session(conn, token).id != actor:
                raise unauthenticated()
            member, role = _acting_member(conn, project, actor)
            revision = (
                task_results.revision_for(conn, project, revision_id) if revision_id else None
            )
            task_id = task_id or revision["task_id"]
            task = _require_working_task(conn, project, task_id)
            if revision and revision["task_id"] != task_id:
                raise not_found("Редакция результата")
            if not authorized_action(task, member, role, action):
                raise DomainError("forbidden", MESSAGES["forbidden"], 403)
            if (
                isinstance(command, ProblemObservation)
                and command.relationship in {"confirmed_recurrence", "corrected_resolution"}
                and role != "teamlead"
            ):
                raise DomainError("forbidden", "Требуются полномочия тимлида.", 403)
            if key:
                replay = conn.execute(
                    """SELECT task_id,actor_id,input,result FROM task_execution_requests
                       WHERE project_id=? AND key=?""",
                    (project, key),
                ).fetchone()
                if replay:
                    if tuple(replay[:3]) != (task_id, actor, payload):
                        raise DomainError(
                            "idempotency_conflict", "Ключ использован в другом запросе."
                        )
                    receipt = json.loads(replay[3])
                    if role == "mentor":
                        return _review_card(receipt, _assigned_reviews(conn, project, member))
                    return receipt
            if verify_source:
                verify_source(conn)
            if task["version"] != command.expected_version:
                raise DomainError("version_conflict", "Обновите версию задачи.")
            if (
                action == "complete"
                and task["priority"] == "critical"
                and task["execution"]["work_status"] == "review"
                and task["confirmation_policy"] != "milestone"
                and command.critical_review is None
                and not signed_review(conn, project, str(command.result_id))
            ):
                raise DomainError(
                    "critical_review_required", "Укажите основание критической проверки."
                )
            if action not in {
                "resolve_blocker",
                "create_result",
                "add_evidence",
                "record_review",
                "record_critical_review",
            } and (denial := action_denial(task, member, role, action)):
                raise DomainError(denial, MESSAGES[denial])

            record = repo.get("tasks", task_id)
            at = now()
            previous = task["execution"]["work_status"]
            blockers = task["execution"]["blockers"]
            links = []
            if isinstance(command, TransitionWrite):
                reason = command.reason
                if command.critical_review is not None and (
                    action != "complete" or task["priority"] != "critical"
                ):
                    raise DomainError(
                        "invalid_result_argument", "Команда не принимает проверку.", 422
                    )
                if action in task_results.RESULT_ACTIONS:
                    if action == "complete" and task["priority"] == "critical":
                        current = task_results.revision_for(conn, project, str(command.result_id))
                        task_results.require_current(task, current)
                        if command.critical_review:
                            sign_review(
                                conn,
                                task,
                                current,
                                actor,
                                member,
                                at,
                                command.critical_review,
                                self.settings,
                                time(),
                            )
                        else:
                            validate_signed(conn, task, current)
                    links, reason = task_results.apply_result_transition(
                        conn, task, record, command, at
                    )
                    kind = action
                else:
                    if command.result_id or command.result_version is not None or command.review_id:
                        raise DomainError(
                            "invalid_result_argument", "Команда не принимает результат.", 422
                        )
                    kind = transition(record, command.action, command.reason)
                if action not in {"start", "submit_for_review"}:
                    links += [
                        {"kind": "dependent_task", "id": dependent}
                        for dependent in task["execution"]["downstream_task_ids"]
                    ]
            elif isinstance(command, BlockerWrite):
                kind, reason = "blocker_added", command.description
                new_blocker = add_blocker(conn, task, command, actor, at)
                links = [{"kind": "blocker", "id": new_blocker}]
                if command.related_task_id:
                    links.append({"kind": "related_task", "id": str(command.related_task_id)})
                blockers = manual_blockers(conn, project, task_id=task_id) + [
                    item for item in blockers if item["source"] == "server"
                ]
            elif isinstance(command, ProblemObservation):
                kind, observed = observe_problem(conn, task, blocker_id, command, actor, at)
                reason, links = command.observation, [{"kind": "blocker", "id": observed}]
                blockers = manual_blockers(conn, project, task_id=task_id) + [
                    item for item in blockers if item["source"] == "server"
                ]
            elif isinstance(command, ResultWrite):
                kind, reason = "result_created", None
                id_ = task_results.create_revision(conn, task, member, actor, at, command)
                links = [{"kind": "result", "id": id_}]
            elif isinstance(command, EvidenceWrite):
                kind, reason = "evidence_added", None
                id_ = task_results.add_evidence(
                    conn, task, revision, actor, member, role, at, command, file
                )
                links = [{"kind": "evidence", "id": id_}, {"kind": "result", "id": revision_id}]
            elif isinstance(command, ReviewWrite):
                kind, reason = "criterion_reviewed", command.reason
                id_ = task_results.record_review(conn, task, revision, actor, member, at, command)
                links = [{"kind": "review", "id": id_}, {"kind": "result", "id": revision_id}]
            elif isinstance(command, CriticalDecisionWrite):
                kind, reason = "critical_review_recorded", None
                task_results.require_current(task, revision)
                if previous != "review" or task_results.completion_context_denial(task, revision):
                    raise DomainError(
                        "result_context_stale", "Нужна актуальная редакция на проверке."
                    )
                id_ = sign_review(
                    conn, task, revision, actor, member, at, command, self.settings, time()
                )
                links = [
                    {"kind": "critical_review", "id": id_},
                    {"kind": "result", "id": revision_id},
                ]
            else:
                kind, reason = "blocker_resolved", command.reason
                resolve_blocker(conn, task, blocker_id, actor, reason, at)
                links = [{"kind": "blocker", "id": blocker_id}]
                blockers = [item for item in blockers if item["id"] != blocker_id]

            record_task_change(
                repo,
                record,
                actor,
                kind,
                at,
                previous_work_status=previous,
                reason=reason,
                links=links,
                previous_status=task["status"],
                new_status=effective_status(record["status"], blockers),
            )
            if conn.execute("PRAGMA user_version").fetchone()[0] >= 37 and kind in {
                "blocker_added",
                "blocker_recurred",
                "blocker_reopened",
                "blocker_resolved",
            }:
                from backend.services import work_support

                work_support.refresh(
                    conn,
                    project,
                    int(datetime.fromisoformat(at).timestamp()),
                    circumstances={links[0]["id"]: getattr(command, "circumstance", None)},
                )
            elif (
                kind in {"blocker_added", "blocker_recurred", "blocker_reopened"}
                and task["priority"] == "critical"
                and conn.execute("PRAGMA user_version").fetchone()[0] >= 25
                and not project_completed(conn, project)
            ):
                _propose_critical_follow_up(conn, project, task, links[0]["id"], at)
            if task["priority"] == "critical" and kind in {
                "blocker_added",
                "blocker_recurred",
                "blocker_reopened",
                "blocker_resolved",
            }:
                from backend.services.hako_proactive import review_critical_change

                review_critical_change(
                    conn,
                    project,
                    int(datetime.fromisoformat(at).timestamp()),
                    self.settings.hako_defense_audit_lead_seconds,
                    self.settings.hako_defense_critical_seconds,
                )
            card = _public_task(_require_working_task(conn, project, task_id))
            if role == "mentor":
                card = _review_card(card, _assigned_reviews(conn, project, member))
            result = PlannedTask.model_validate(card).model_dump(mode="json", exclude_unset=True)
            if key:
                conn.execute(
                    """INSERT INTO task_execution_requests
                       (project_id,key,plan_id,task_id,actor_id,input,result)
                       VALUES (?,?,?,?,?,?,?)""",
                    (project, key, task["plan_id"], task_id, actor, payload, encode(result)),
                )
            return result


def working_actions(
    conn: Connection, project: str, task: dict, member: str, role: str, settings: Settings
) -> dict:
    actions = availability_actions(task, member, role)
    current = task["current_result"]
    if task["priority"] == "critical" and current and actions["complete"]["allowed"]:
        state = lookup_state(conn, project, current["id"], settings, time(), task=task)
        if state["state"] not in {"completed", "unavailable", "invalid"}:
            actions["complete"] = {"allowed": False, "code": "critical_review_required"}
    return actions


def _require_working_task(conn: Connection, project: str, task_id: str) -> dict:
    approved = plan_version(conn, project, state="approved")
    if approved:
        tasks, _ = _review_tasks(conn, project, approved, basis(conn, project))
        for task in tasks:
            if task["id"] == task_id:
                return task
    raise not_found("Задача рабочего плана")


def _acting_member(conn: Connection, project: str, actor: str) -> tuple[str, str]:
    role = active_role(conn, project, actor)
    if role is None:
        raise not_found("Проект")
    member = conn.execute(
        "SELECT id FROM project_memberships WHERE project_id=? AND user_id=? AND state='active'",
        (project, actor),
    ).fetchone()
    return member[0], role


def confirmed_directions(conn: Connection, tasks: list[dict], member: str) -> list[dict]:
    references = []
    for task in tasks:
        current = task["current_result"]
        summary = task.get("result")
        if (
            current
            and current["author_membership_id"] == member
            and summary
            and summary["confirmation_current"]
            and _has_independent_review(conn, task, current, member)
        ):
            references.append(
                {
                    "direction": task["direction"],
                    "task_id": task["id"],
                    "task_version": task["version"],
                    "result_id": current["id"],
                    "result_version": current["version"],
                }
            )
    return references


def _has_independent_review(conn, task, revision, member):
    reviews = task_results.effective_reviews(task_results.review_rows(conn, revision["id"]))
    return bool(task["criteria"]) and all(
        (item := reviews.get(criterion["id"])) is not None
        and item["reviewer_membership_id"] != member
        and task_results.current_positive(conn, task, item)
        for criterion in task["criteria"]
    )


def _propose_critical_follow_up(conn, project, task, blocker, at):
    from backend.services import discussions, hako_mini

    assignee = conn.execute(
        """SELECT m.user_id,p.version FROM project_memberships m
           JOIN plan_versions p ON p.project_id=m.project_id
           WHERE m.project_id=? AND m.id=? AND m.state='active' AND p.id=?
             AND m.role IN ('member','teamlead') AND p.state='approved'""",
        (project, task["assignee_membership_id"], task["plan_id"]),
    ).fetchone()
    if assignee:
        source_basis = {}
        if conn.execute("PRAGMA user_version").fetchone()[0] >= 29:
            source_basis = {"blocker_id": blocker, "task_version": task["version"] + 1}
        before = conn.row_factory
        try:
            hako_mini.open_for_task(
                conn,
                project,
                assignee[0],
                UUID(task["id"]),
                assignee[1],
                scenario="critical_blocker",
                now=datetime.fromisoformat(at),
                **source_basis,
            )
            discussions.propose_critical_blocker(
                conn, project, assignee[0], blocker, int(datetime.fromisoformat(at).timestamp())
            )
        finally:
            conn.row_factory = before
