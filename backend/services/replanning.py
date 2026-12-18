"""Versioned operating changes over the approved baseline; governance owns the transaction."""

import json
from copy import deepcopy
from datetime import datetime, timedelta
from sqlite3 import Connection

from pydantic import ValidationError

from backend.ai.hako_context import check_material
from backend.api.lobby_models import EventDetails
from backend.api.plan_models import PlanContent
from backend.database.defense import project_completed
from backend.database.launch import participants
from backend.database.planning import basis, plan_version
from backend.database.store import Repository, encode
from backend.services import governance_policy as policy
from backend.services import technical_state
from backend.services.assignments import assign
from backend.services.errors import DomainError, not_found
from backend.services.plan_calendar import availability
from backend.services.planning import _validate, _working_tasks
from backend.services.task_execution import record_task_change
from backend.services.work_support import GUIDE, Work, digest

CALENDAR = ("planned_start", "planned_end", "deadline", "work_intervals")


def latest(conn: Connection, project: str) -> tuple[int, dict]:
    if conn.execute("PRAGMA user_version").fetchone()[0] < 37:
        return 0, {}
    row = conn.execute(
        "SELECT revision,data FROM route_revisions WHERE project_id=? "
        "ORDER BY revision DESC LIMIT 1",
        (project,),
    ).fetchone()
    return (row[0], json.loads(row[1])) if row else (0, {})


def fingerprint(conn: Connection, project: str) -> str:
    approved = plan_version(conn, project, state="approved")
    if not approved or project_completed(conn, project):
        raise not_found("Рабочий план")
    tasks = _working_tasks(conn, project)
    return digest(
        [
            approved["id"],
            latest(conn, project)[0],
            basis(conn, project),
            [
                [
                    t["id"],
                    t["version"],
                    t["assignment_version"],
                    t["depends_on"],
                    t["additional_assignee_membership_ids"],
                ]
                for t in tasks
            ],
            [r["id"] for r in technical_state.current_resources(conn, project)],
        ]
    )


def _live(conn, project):
    approved = plan_version(conn, project, state="approved")
    if not approved:
        raise not_found("Рабочий план")
    revision, prior = latest(conn, project)
    tasks = {t["id"]: t for t in _working_tasks(conn, project)}
    data = deepcopy(approved["data"])
    data["reservations"] = prior.get("reservations", data["reservations"])
    by_local = {t["local_id"]: t for t in tasks.values()}
    for item in data["tasks"]:
        t = by_local[item["local_id"]]
        item.update({k: t.get(k) for k in CALENDAR})
        item["depends_on"] = [tasks[parent]["local_id"] for parent in t["depends_on"]]
        if t["assignee_membership_id"]:
            item["assignee_membership_id"] = t["assignee_membership_id"]
        item["additional_assignee_membership_ids"] = t["additional_assignee_membership_ids"]
    return approved, revision, tasks, data, prior.get("contracts", {})


def _fresh(conn, project, payload):
    if (
        fingerprint(conn, project) != payload["expected_basis"]
        or latest(conn, project)[0] != payload["expected_revision"]
    ):
        raise DomainError("version_conflict", "Изменился рабочий маршрут.")
    if source := payload.get("source_blocker_id"):
        if not conn.execute(
            """SELECT 1 FROM task_blockers b JOIN tasks t ON t.id=b.task_id
               WHERE b.project_id=? AND b.id=? AND b.resolved_at IS NULL
                 AND json_extract(t.data,'$.status') IN ('todo','in_progress')""",
            (project, source),
        ).fetchone():
            raise DomainError("version_conflict", "Основание пересмотра больше не действует.")


def required_acceptance(conn: Connection, project: str, payload: dict) -> set[str]:
    _fresh(conn, project, payload)
    _, _, tasks, data, _ = _live(conn, project)
    targets = set()
    seen = set()
    for change in payload["changes"]:
        task = tasks.get(change["task_id"])
        if not task:
            raise not_found("Задача рабочего плана")
        if task["version"] != change["expected_version"]:
            raise DomainError("version_conflict", "Задача изменилась.")
        if task["id"] in seen:
            raise DomainError("invalid_route", "Укажите каждое изменение задачи один раз.", 422)
        seen.add(task["id"])
        target = change.get("assignee_membership_id") or task["assignee_membership_id"]
        if not target:
            raise DomainError("missing_resource", "Выберите доступного исполнителя.")
        targets.add(target)
        others = change.get("additional_assignee_membership_ids")
        targets.update(task["additional_assignee_membership_ids"] if others is None else others)
    if (reservations := payload.get("reservations")) is not None:
        for item in reservations:
            if item not in data["reservations"]:
                targets.add(item["membership_id"])
    if not seen and (reservations is None or reservations == data["reservations"]):
        raise DomainError("invalid_route", "Предложение не содержит изменений.", 422)
    return targets


def _check_collaborators(plan, profiles, event, changed):
    """The normal plan validator schedules primary owners. Also protect concurrent helpers."""
    busy = {member: [] for member in profiles}
    for r in plan.reservations:
        busy[str(r.membership_id)].append((r.window.start, r.window.end, None))
    for task in plan.tasks:
        for person in (task.assignee_membership_id, *task.additional_assignee_membership_ids):
            member = str(person)
            if member not in profiles:
                continue
            busy[member].extend(
                (part.start, part.end, task.local_id) for part in task.work_intervals
            )
    for task in plan.tasks:
        for extra in task.additional_assignee_membership_ids:
            member = str(extra)
            if member not in profiles:
                raise DomainError("missing_resource", "Нет доступного соисполнителя.")
            windows = availability(profiles[member], event)
            for part in task.work_intervals:
                if task.local_id in changed and (
                    not windows or not any(a <= part.start and part.end <= b for a, b in windows)
                ):
                    raise DomainError("missing_resource", "Окно соисполнителя недоступно.")
                if any(
                    ref != task.local_id
                    and (task.local_id in changed or ref in changed or ref is None)
                    and a < part.end
                    and part.start < b
                    for a, b, ref in busy[member]
                ):
                    raise DomainError("missing_resource", "Окна работы соисполнителя пересекаются.")


def _candidate(conn, project, payload, clock):
    approved, revision, tasks, data, contracts = _live(conn, project)
    current = basis(conn, project)
    if not current or approved["basis"] != current:
        raise DomainError("plan_stale", "Сначала актуализируйте основания рабочего плана.")
    records = {item["local_id"]: item for item in data["tasks"]}
    before = deepcopy(data)
    before_contracts = deepcopy(contracts)
    changed = set()
    resources = {r["id"]: r for r in technical_state.current_resources(conn, project)}
    for change in payload["changes"]:
        tid = change["task_id"]
        task = tasks[tid]
        if task["status"] not in {"todo", "in_progress", "deferred"}:
            raise DomainError(
                "invalid_transition", "Оставьте завершённую работу и проверку без изменений."
            )
        item = records[task["local_id"]]
        prior = deepcopy(item)
        if change.get("assignee_membership_id"):
            item["assignee_membership_id"] = change["assignee_membership_id"]
        if change.get("additional_assignee_membership_ids") is not None:
            item["additional_assignee_membership_ids"] = change[
                "additional_assignee_membership_ids"
            ]
        if item["reviewer_membership_id"] in [
            item["assignee_membership_id"],
            *item["additional_assignee_membership_ids"],
        ]:
            raise DomainError(
                "independent_reviewer_required", "Проверяющий не может выполнять задачу."
            )
        if (parents := change.get("depends_on")) is not None:
            if not set(parents) <= tasks.keys() or any(
                tasks[p]["status"] == "canceled" for p in parents
            ):
                raise DomainError("invalid_dependency", "Уточните доступные зависимости задачи.")
            item["depends_on"] = [tasks[p]["local_id"] for p in parents]
        if (revisions := change.get("contract_revision_ids")) is not None:
            if len(set(revisions)) != len(revisions) or any(
                ref not in resources
                or resources[ref]["kind"] != "contract"
                or not technical_state.version_links_current(resources[ref]["data"], resources)
                for ref in revisions
            ):
                raise DomainError("invalid_contract", "Проверьте согласованную редакцию контракта.")
            # This changes additional working dependencies only, never the canonical contract.
            contracts[tid] = sorted(revisions)
        if calendar := change.get("calendar"):
            item.update(calendar)
            intervals = calendar["work_intervals"]
            starts = [part["start"] for part in intervals]
            if calendar["planned_start"]:
                starts.append(calendar["planned_start"])
            if any(datetime.fromisoformat(value) < clock for value in starts):
                raise DomainError("calendar_in_past", "Выберите доступное будущее окно.")
        if item == prior and contracts.get(tid, []) == before_contracts.get(tid, []):
            raise DomainError("invalid_route", "Нет изменения рабочего задания.")
        changed.add(task["local_id"])
    if payload.get("reservations") is not None:
        for r in payload["reservations"]:
            check_material(r["reason"])
            if (
                r not in before["reservations"]
                and datetime.fromisoformat(r["window"]["start"]) < clock
            ):
                raise DomainError("calendar_in_past", "Выберите будущее окно резерва.")
        data["reservations"] = payload["reservations"]
    try:
        model = PlanContent.model_validate(data)
    except ValidationError:
        raise DomainError("invalid_route", "Проверьте сроки и связи маршрута.", 422) from None
    original = _validate(conn, project, current, PlanContent.model_validate(before), None)
    after = _validate(conn, project, current, model, None)
    known = {encode(error) for error in original["errors"]}
    if any(
        error.get("task_id") in changed
        or encode(error) not in known
        or error.get("code")
        in {"dependency_cycle", "independent_reviewer_required", "invalid_assignee"}
        for error in after["errors"]
    ):
        raise DomainError(
            "route_invalid", "Нарушены сроки, ресурсы, зависимости или независимость проверки."
        )
    _check_collaborators(
        model, participants(conn, project), EventDetails.model_validate(current["event"]), changed
    )
    return approved, revision, tasks, data, contracts, after


def _record(conn, project, decision, approved, revision, data, contracts, at):
    conn.execute(
        """INSERT INTO route_revisions
           (decision_id,project_id,plan_id,revision,data,created_at) VALUES (?,?,?,?,?,?)""",
        (
            decision,
            project,
            approved["id"],
            revision + 1,
            encode(
                {
                    "reservations": data["reservations"],
                    "tasks": data["tasks"],
                    "contracts": contracts,
                }
            ),
            at,
        ),
    )


def record_existing(conn: Connection, project: str, decision: str, at: int) -> None:
    if conn.execute("PRAGMA user_version").fetchone()[0] < 37:
        return
    approved, revision, _, data, contracts = _live(conn, project)
    _record(conn, project, decision, approved, revision, data, contracts, at)


def apply(
    repo: Repository,
    project: str,
    actor: str,
    payload: dict,
    decision: str,
    clock: datetime,
    at: int,
) -> str:
    conn = repo.connection
    _fresh(conn, project, payload)
    approved, revision, tasks, data, contracts, _ = _candidate(conn, project, payload, clock)
    records = {item["local_id"]: item for item in data["tasks"]}
    for change in payload["changes"]:
        tid = change["task_id"]
        old = tasks[tid]
        updated = records[old["local_id"]]
        target = updated["assignee_membership_id"]
        assign(
            conn,
            project,
            actor,
            tid,
            target,
            old["assignment_version"],
            governance_decision=decision,
        )
        assistants = set(updated["additional_assignee_membership_ids"])
        for former in set(old["additional_assignee_membership_ids"]) - assistants:
            conn.execute(
                "UPDATE task_collaborators SET ended_at=? WHERE task_id=? AND membership_id=?",
                (clock.isoformat(), tid, former),
            )
        for helper in assistants - set(old["additional_assignee_membership_ids"]):
            conn.execute(
                """INSERT INTO task_collaborators(project_id,plan_id,task_id,membership_id)
                   VALUES (?,?,?,?) ON CONFLICT(task_id,membership_id)
                   DO UPDATE SET ended_at=NULL""",
                (project, approved["id"], tid, helper),
            )
        if (parents := change.get("depends_on")) is not None:
            conn.execute(
                "DELETE FROM task_dependencies WHERE task_id=? AND project_id=?", (tid, project)
            )
            conn.executemany(
                "INSERT INTO task_dependencies VALUES (?,?,?,?)",
                [(tid, p, project, approved["id"]) for p in parents],
            )
        stored = repo.get("tasks", tid)
        if change.get("calendar"):
            stored.update({key: updated[key] for key in CALENDAR})
            for name, edge, select in (
                ("planned_start", "start", min),
                ("planned_end", "end", max),
            ):
                stored[name] = stored[name] or select(
                    (part[edge] for part in stored["work_intervals"]), default=None
                )
        links = [{"kind": "membership", "id": ref} for ref in [target, *sorted(assistants)]]
        links.extend({"kind": "related_task", "id": p} for p in change.get("depends_on") or [])
        record_task_change(
            repo,
            stored,
            actor,
            "route_replanned",
            clock.isoformat(),
            previous_work_status=old["status"],
            reason=payload["reason"],
            links=links,
        )
    _record(conn, project, decision, approved, revision, data, contracts, at)
    return payload["changes"][0]["task_id"] if len(payload["changes"]) == 1 else decision


def _calendar_options(work, task, clock):
    """Use only declared free windows. The full graph is checked for each proposed move."""
    owner = task["assignee_membership_id"]
    estimate = task["estimate_minutes"]
    if not owner or not estimate or not task["work_intervals"]:
        return
    profiles = participants(work.conn, work.project)
    event = EventDetails.model_validate(work.plan["basis"]["event"])
    openings = availability(profiles.get(owner, {}), event, clock) or []
    boundaries = {
        datetime.fromisoformat(i["end"])
        for other in work.tasks.values()
        for i in other["work_intervals"]
        if other["id"] != task["id"]
    }
    _, _, _, data, _ = _live(work.conn, work.project)
    boundaries.update(datetime.fromisoformat(r["window"]["end"]) for r in data["reservations"])
    for start, limit in openings:
        for moment in sorted({start} | {end for end in boundaries if start < end < limit}):
            end = moment + timedelta(minutes=estimate)
            if end > limit:
                continue
            if (
                task["planned_start"]
                and moment == datetime.fromisoformat(task["planned_start"])
                and task["planned_end"]
                and end == datetime.fromisoformat(task["planned_end"])
            ):
                continue
            yield {
                "calendar": {
                    "planned_start": moment.isoformat(),
                    "planned_end": end.isoformat(),
                    "deadline": end.isoformat(),
                    "work_intervals": [{"start": moment.isoformat(), "end": end.isoformat()}],
                }
            }


def _proposal(work, task, source, reason, revision, signature, clock):
    """Offer only a validated patch, without committing any change or implicit acceptance."""
    conn, project = work.conn, work.project
    if conn.execute(
        """SELECT 1 FROM governance_proposals WHERE project_id=? AND kind='replan'
           AND status IN ('pending','accepted','rejected')
           AND json_extract(payload,'$.expected_basis')=?
           AND json_extract(payload,'$.source_blocker_id') IS ?""",
        (project, signature, source),
    ).fetchone():
        return None
    current = task["assignee_membership_id"]
    helpers = task["additional_assignee_membership_ids"]
    options = []
    if not task["needs_assignment"]:
        choices = work.candidates(current, task["direction"], task=task)
    else:
        choices = work.candidates("", task["direction"], task=task)
    for member, _, _, _ in choices:
        if work.people[member][1] == "mentor" or member == task["reviewer_membership_id"]:
            continue
        if reason not in {"person_unavailable", "assignment"} and member not in helpers:
            options.append({"additional_assignee_membership_ids": [*helpers, member]})
        options.append(
            {
                "assignee_membership_id": member,
                "additional_assignee_membership_ids": [m for m in helpers if m != member],
            }
        )
    if reason in {"deadline_risk", "overdue", "service_unavailable", "dependency_change"}:
        options.extend(_calendar_options(work, task, clock))
    for option in options:
        change = {"task_id": task["id"], "expected_version": task["version"], **option}
        proposal = {
            "field": "route",
            "expected_revision": revision,
            "expected_basis": signature,
            "source_blocker_id": source,
            "changes": [change],
            "reason": "Распределить работу с учётом препятствия и действующих назначений.",
        }
        try:
            _candidate(conn, project, proposal, clock)
        except DomainError:
            continue
        return proposal
    return None


def view(conn: Connection, project: str, actor: str, now: int, clock: datetime) -> dict:
    member, role, _ = policy.identity(conn, project, actor)
    work = Work(conn, project, now)
    state = work.authority
    if not state or (
        role == "mentor" and (state.coordinator != member or "replan" not in state.actions)
    ):
        raise not_found("Рабочий маршрут")
    approved, revision, _, data, contracts = _live(conn, project)
    signature = fingerprint(conn, project)
    event = approved["basis"]["event"]
    scheduled = []
    affected = []
    notices = []
    active_requirements = set()
    for task in work.tasks.values():
        if task["required"]:
            active_requirements.update(task["requirement_ids"])
        if task["status"] in {"done", "canceled"}:
            continue
        scheduled.append(
            {
                key: task.get(key)
                for key in (
                    "id",
                    "version",
                    "assignee_membership_id",
                    "additional_assignee_membership_ids",
                    "deadline",
                    "work_intervals",
                    "depends_on",
                    "status",
                    "priority",
                    "required",
                )
            }
            | {"contract_revision_ids": contracts.get(task["id"], [])}
        )
        if task["execution"]["work_status"] == "review":
            continue
        issues = list(task["execution"]["blockers"])
        if not issues and task.get("deadline") and task["execution"]["work_status"] != "deferred":
            remaining = (datetime.fromisoformat(task["deadline"]) - clock).total_seconds()
            if remaining <= 0 or (
                task["status"] == "todo"
                and task.get("estimate_minutes")
                and remaining < task["estimate_minutes"] * 60
            ):
                issues.append(
                    {"source": "server", "kind": "overdue" if remaining <= 0 else "deadline_risk"}
                )
        for issue in issues:
            if issue["source"] == "manual":
                source = issue["id"]
                info = conn.execute(
                    """SELECT circumstance FROM work_support WHERE blocker_id=?
                       ORDER BY rowid DESC LIMIT 1""",
                    (source,),
                ).fetchone()
                reason = info[0] if info else "blocker"
            elif issue["kind"] in {
                "technical_context",
                "assignment",
                "plan_review",
                "deadline_risk",
                "overdue",
            }:
                source, reason = None, issue["kind"]
            else:
                continue
            if (
                reason == "blocker"
                and task["priority"] not in {"high", "critical"}
                and not task["integration"]
                and not task["execution"]["downstream_task_ids"]
            ):
                continue
            if conn.execute(
                """SELECT 1 FROM governance_proposals WHERE project_id=? AND kind='replan'
                   AND status IN ('accepted','rejected')
                   AND json_extract(payload,'$.source_blocker_id')=?
                   AND (status='accepted' OR json_extract(payload,'$.expected_basis')=?)""",
                (project, source, signature),
            ).fetchone():
                continue
            proposal = _proposal(work, task, source, reason, revision, signature, clock)
            affected.extend(task["execution"]["downstream_task_ids"])
            notices.append(
                {
                    "task_id": task["id"],
                    "basis": reason,
                    "source_blocker_id": source,
                    "consequence": "Угроза зависимым задачам."
                    if task["execution"]["downstream_task_ids"]
                    else "Требуется пересмотр доступных ресурсов.",
                    "benefit": "Сохранить проверенные результаты и продолжить оставшуюся работу.",
                    "new_risk": "Нужно передать контекст и независимо проверить результат.",
                    "next_step": GUIDE.get(
                        reason, "Перепроверьте назначение и согласованные входы задачи."
                    ),
                    "proposal": proposal,
                    "missing_resource": proposal is None,
                }
            )
    return {
        "plan_id": approved["id"],
        "revision": revision,
        "basis": signature,
        "tasks": scheduled,
        "reservations": data["reservations"],
        "submission_deadline": event.get("submission_deadline"),
        "defense_at": event.get("defense_at"),
        "recommendations": notices,
        "affected_task_ids": sorted(set(affected)),
        "required_coverage_ids": sorted(active_requirements),
        "test_first": [
            t["id"]
            for t in work.tasks.values()
            if t["status"] not in {"done", "canceled"}
            and (t["priority"] == "critical" or t["integration"])
        ],
        "can_run_in_parallel": [
            row["id"]
            for row in scheduled
            if row["status"] in {"todo", "in_progress"} and row["id"] not in affected
        ],
        "optional_scope": [row["id"] for row in scheduled if not row["required"]],
        "history": [
            {"revision": n, "decision_id": i, "created_at": at}
            for n, i, at in conn.execute(
                """SELECT revision,decision_id,created_at FROM route_revisions
                          WHERE project_id=? ORDER BY revision DESC""",
                (project,),
            )
        ],
    }
