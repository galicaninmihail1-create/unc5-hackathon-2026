"""Plan history, transactional approval and the working task snapshot."""

import json
from collections import defaultdict
from collections.abc import Callable
from datetime import datetime
from sqlite3 import Connection
from uuid import uuid4

from backend.api.lobby_models import EventDetails
from backend.api.plan_models import ApprovePlan, DraftWrite, PlanContent, PlanTask
from backend.config import Settings
from backend.database.launch import candidate_case_id, effective_case_id, participants
from backend.database.membership import active_role, record_event
from backend.database.planning import basis, decode_plan, plan_version
from backend.database.store import Database, Repository, encode
from backend.services.assignments import assign, assignment_view, assignments
from backend.services.coverage import accept_gaps
from backend.services.errors import DomainError, not_found
from backend.services.hako_jobs import operation_state
from backend.services.launch import check_version, requirements
from backend.services.plan_calendar import utc_now
from backend.services.plan_impact import task_impact
from backend.services.plan_validation import validate_plan
from backend.services.projects import new_record, now


def require_lead(conn: Connection, project: str, actor: str) -> None:
    if active_role(conn, project, actor) != "teamlead":
        raise DomainError("forbidden", "Требуются полномочия тимлида.", 403)


def _require_basis(conn: Connection, project: str) -> dict:
    current = basis(conn, project)
    if current is None:
        raise DomainError("planning_prerequisites", "Утвердите актуальный паспорт проекта.")
    return current


def _validate(
    conn: Connection, project: str, current: dict, plan: PlanContent, as_of: datetime
) -> dict:
    return validate_plan(
        plan,
        participants(conn, project),
        requirements(conn, project, current),
        EventDetails.model_validate(current["event"]),
        mentor_reviewers=frozenset(current["mentor_reviewer_ids"]),
        requirements_revision_id=current["requirements_id"],
        as_of=as_of,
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
    require_lead(conn, project, actor)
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
        mode="json", exclude={"local_id", "assignee_membership_id", "depends_on", "milestone_id"}
    )
    data.update(
        planned_start=(
            task.planned_start or min(part.start for part in task.work_intervals)
        ).isoformat(),
        planned_end=(task.planned_end or max(part.end for part in task.work_intervals)).isoformat(),
        status="todo",
        version=1,
        sprint_id=None,
        story_id=None,
        assignee=None,
        history=[{"kind": "created", "actor_id": author, "at": now(), "version": 1}],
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
    dependencies = {}
    for task_id, parent, state in conn.execute(
        """SELECT d.task_id,d.prerequisite_id,json_extract(t.data,'$.status')
           FROM task_dependencies d JOIN tasks t ON t.id=d.prerequisite_id
           WHERE d.project_id=? ORDER BY d.prerequisite_id""",
        (project,),
    ):
        dependencies.setdefault(task_id, []).append((parent, state))
    tasks = []
    for raw, plan_id, local_id, point in conn.execute(
        """SELECT t.data,p.plan_id,p.local_id,p.milestone_id
           FROM plan_tasks p JOIN tasks t ON t.id=p.task_id AND t.project_id=p.project_id
           WHERE p.project_id=? ORDER BY t.rowid""",
        (project,),
    ):
        task = json.loads(raw)
        task = assignment_view(task, links.get(task["id"])) | {
            "local_id": local_id,
            "plan_id": plan_id,
            "milestone_id": point,
            "depends_on": [parent for parent, _ in dependencies.get(task["id"], [])],
            "unmet_dependency_ids": [
                parent for parent, state in dependencies.get(task["id"], []) if state != "done"
            ],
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
    return tasks, impact


def _working_milestones(conn: Connection, plan_id: str, tasks: list[dict]) -> list[dict]:
    return [
        json.loads(raw)
        | {
            "id": id_,
            "local_id": local_id,
            "task_ids": [task["id"] for task in tasks if task["milestone_id"] == id_],
        }
        for id_, local_id, raw in conn.execute(
            "SELECT id,local_id,data FROM plan_milestones WHERE plan_id=? ORDER BY rowid",
            (plan_id,),
        )
    ]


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
    def __init__(self, database: Database, clock: Callable[[], datetime] = utc_now) -> None:
        self.database, self.clock = database, clock

    def save(self, project: str, actor: str, body: DraftWrite) -> dict:
        with self.database.transaction(write=True) as repo:
            return write_draft(repo.connection, project, actor, body, as_of=self.clock())

    def validate(self, project: str, actor: str, expected: int) -> dict:
        with self.database.transaction() as repo:
            conn = repo.connection
            require_lead(conn, project, actor)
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

    def approve(self, project: str, actor: str, key: str, body: ApprovePlan) -> dict:
        with self.database.transaction(write=True) as repo:
            conn = repo.connection
            require_lead(conn, project, actor)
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

    def versions(self, project: str, limit: int, offset: int) -> list[dict]:
        with self.database.transaction() as repo:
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
            result = plan_version(repo.connection, project, id_=id_)
            if not result:
                raise not_found("Версия плана")
            if compare_to:
                base = plan_version(repo.connection, project, id_=compare_to)
                if base is None:
                    raise not_found("Версия для сравнения")
                result["comparison"] = _compare(base, result)
            return result

    def state(self, project: str, settings: Settings) -> dict:
        with self.database.transaction() as repo:
            conn = repo.connection
            current = basis(conn, project)
            draft = plan_version(conn, project, state="draft")
            approved = plan_version(conn, project, state="approved")
            visible = approved or draft
            needs_review = bool(visible and visible["basis"] != current)
            tasks, impact = (
                _review_tasks(conn, project, approved, current) if approved else ([], None)
            )
            validation = visible["validation"] if visible else None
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
                "tasks": tasks,
                "milestones": _working_milestones(conn, approved["id"], tasks) if approved else [],
                "validation": validation,
            }

    def my_tasks(self, project: str, actor: str) -> list[dict]:
        with self.database.transaction() as repo:
            conn = repo.connection
            member, _ = _acting_member(conn, project, actor)
            approved = plan_version(conn, project, state="approved")
            if not approved:
                return []
            tasks, _ = _review_tasks(conn, project, approved, basis(conn, project))
            return [task for task in tasks if task["assignee_membership_id"] == member]

    def start_task(self, project: str, actor: str, task_id: str, expected: int) -> dict:
        with self.database.transaction(write=True) as repo:
            conn = repo.connection
            member, role = _acting_member(conn, project, actor)
            approved = plan_version(conn, project, state="approved")
            if not approved:
                raise not_found("Задача рабочего плана")
            tasks, _ = _review_tasks(conn, project, approved, basis(conn, project))
            task = next((task for task in tasks if task["id"] == task_id), None)
            if task is None:
                raise not_found("Задача рабочего плана")
            if task["needs_assignment"] or (
                role != "teamlead" and task["assignee_membership_id"] != member
            ):
                raise DomainError(
                    "forbidden", "Начать задачу может её исполнитель или тимлид.", 403
                )
            if task["version"] != expected:
                raise DomainError("version_conflict", "Обновите версию задачи.")
            if task["impact"]["status"] != "unaffected":
                raise DomainError(
                    "plan_task_needs_review", "Проверьте влияние изменений на задачу."
                )
            if task["status"] != "todo":
                raise DomainError("invalid_transition", "Начать можно только задачу к выполнению.")
            if task["unmet_dependency_ids"]:
                raise DomainError(
                    "unmet_dependencies", "Сначала завершите обязательные предпосылки."
                )
            stored = repo.get("tasks", task_id)
            stored.update(status="in_progress", version=expected + 1, updated_at=now())
            stored["history"].append(
                {
                    "kind": "started",
                    "actor_id": actor,
                    "at": stored["updated_at"],
                    "version": stored["version"],
                }
            )
            repo.save("tasks", stored)
            record_event(
                conn,
                project,
                actor,
                "plan_task_started",
                task_id=task_id,
                version=stored["version"],
            )
            return task | {
                key: stored[key] for key in ("status", "version", "updated_at", "history")
            }


def _acting_member(conn: Connection, project: str, actor: str) -> tuple[str, str]:
    role = active_role(conn, project, actor)
    if role is None:
        raise not_found("Проект")
    if role not in {"teamlead", "member"}:
        raise DomainError("forbidden", "Действие доступно участникам команды.", 403)
    member = conn.execute(
        "SELECT id FROM project_memberships WHERE project_id=? AND user_id=? AND state='active'",
        (project, actor),
    ).fetchone()
    return member[0], role
