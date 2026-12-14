"""Human checkpoint verification with atomic completion of linked milestone tasks."""

import json
from contextlib import nullcontext
from graphlib import TopologicalSorter
from sqlite3 import Connection
from uuid import uuid4

from backend.api.verification_models import MilestoneWrite
from backend.database.membership import record_event
from backend.database.store import Database, Repository, encode
from backend.services.auth import unauthenticated, user_for_session
from backend.services.critical_review import validate_signed
from backend.services.errors import DomainError, not_found
from backend.services.planning import _require_working_task
from backend.services.projects import now
from backend.services.task_execution import record_task_change
from backend.services.task_results import complete_result, result_denial, revision_for
from backend.services.technical_state import integration_runs
from backend.services.verification import (
    VerificationService,
    check_proof,
    decide_requirement,
    decision_current,
    latest_decisions,
    proof_is_current,
    verification_context,
)


def point_for(conn: Connection, project: str, identifier: str) -> dict:
    row = conn.execute(
        """SELECT m.plan_id,m.data FROM plan_milestones m JOIN plan_versions p ON p.id=m.plan_id
           WHERE m.project_id=? AND m.id=? AND p.state='approved'""",
        (project, identifier),
    ).fetchone()
    if not row:
        raise not_found("Контрольная точка")
    return json.loads(row[1]) | {"id": identifier, "plan_id": row[0]}


def linked_tasks(point: dict, tasks: dict) -> dict:
    return {
        key: task
        for key, task in tasks.items()
        if task["milestone_id"] == point["id"]
        and (task["required"] or task["confirmation_policy"] == "milestone")
    }


def history_rows(conn: Connection, project: str, point: str, limit: int, offset: int) -> list:
    cursor = conn.execute(
        """SELECT * FROM milestone_confirmations WHERE project_id=? AND milestone_id=?
           ORDER BY version DESC LIMIT ? OFFSET ?""",
        (project, point, limit, offset),
    )
    fields = [column[0] for column in cursor.description]
    return [dict(zip(fields, row, strict=True)) for row in cursor]


def is_current(conn: Connection, record: dict, tasks: dict, latest: dict, reqs: dict) -> bool:
    saved = json.loads(record["basis"])
    if saved.get("integration_runs"):
        try:
            if (
                integration_runs(conn, record["project_id"], record["milestone_id"], tasks)
                != (saved["integration_runs"])
            ):
                return False
        except DomainError:
            return False
    return all(
        proof_is_current(tasks.get(proof["task_id"]), proof) for proof in saved["results"]
    ) and all(
        key in latest
        and latest[key]["id"] == id_
        and decision_current(conn, latest[key], reqs.get(key), tasks)
        for key, id_ in saved["requirements"].items()
    )


def public(record: dict, current: bool) -> dict:
    return {
        key: val for key, val in record.items() if key not in {"basis", "input", "request_key"}
    } | {
        "verification": json.loads(record["input"]),
        "current": current,
    }


def point_state(
    conn: Connection,
    project: str,
    point: dict,
    reqs: dict,
    tasks: dict,
    latest: dict | None = None,
) -> dict:
    linked = linked_tasks(point, tasks)
    latest = latest if latest is not None else latest_decisions(conn, project)
    required = point["requirement_ids"]
    blockers = []
    if point.get("requires_integration_evidence"):
        try:
            integration_runs(conn, project, point["id"], tasks)
        except DomainError as error:
            blockers.append(error.code)
    for task in linked.values():
        result = task.get("result")
        ready = (
            task.get("joint_milestone_ready")
            and task["confirmation_policy"] == "milestone"
            and task["execution"]["work_status"] == "review"
            and result
            and not result["needs_review"]
            and result["confirmed_criterion_count"] == result["required_criterion_count"]
        )
        if not ready and not (result and result["confirmation_current"]):
            blockers.append("milestone_task_result_required")
            break
    if any(
        key not in latest
        or not decision_current(conn, latest[key], reqs.get(key), tasks)
        or json.loads(latest[key]["input"])["decision"] != "confirmed"
        for key in required
    ):
        blockers.append("requirement_confirmation_required")
    history = history_rows(conn, project, point["id"], 1, 0)
    previous = history[0] if history else None
    state = (
        "confirmed"
        if previous and is_current(conn, previous, tasks, latest, reqs)
        else "needs_review"
        if previous
        else "waiting"
        if blockers
        else "ready_for_review"
    )
    return {
        "id": point["id"],
        "plan_id": point["plan_id"],
        "version": previous["version"] if previous else 0,
        "state": state,
        "blockers": blockers,
        "required_task_ids": list(linked),
        "requirement_ids": required,
        "readiness_criteria": point["readiness_criteria"],
        "expected_artifacts": point["expected_artifacts"],
        "verification_rules": point["verification_rules"],
        "integration_scope": point.get("integration_scope"),
    }


class MilestoneVerificationService:
    def __init__(self, database: Database) -> None:
        self.database = database

    def state(self, project: str, actor: str, identifier: str) -> dict:
        with self.database.transaction() as repo:
            conn = repo.connection
            VerificationService._require_role(conn, project, actor)
            point = point_for(conn, project, identifier)
            _, reqs, tasks = verification_context(conn, project)
            return point_state(conn, project, point, reqs, tasks)

    def history(self, project: str, actor: str, identifier: str, limit: int, offset: int) -> list:
        with self.database.transaction() as repo:
            conn = repo.connection
            VerificationService._require_role(conn, project, actor)
            point_for(conn, project, identifier)
            _, reqs, tasks = verification_context(conn, project)
            latest = latest_decisions(conn, project)
            return [
                public(
                    record,
                    index == 0 and not offset and is_current(conn, record, tasks, latest, reqs),
                )
                for index, record in enumerate(
                    history_rows(conn, project, identifier, limit, offset)
                )
            ]

    def confirm(
        self,
        project: str,
        actor: str,
        identifier: str,
        body: MilestoneWrite,
        key: str,
        token: str | None,
        *,
        governance_repo: Repository | None = None,
    ) -> dict:
        payload = body.model_dump(mode="json")
        if not body.integration_run_ids:
            payload.pop("integration_run_ids")
        transaction = (
            nullcontext(governance_repo)
            if governance_repo
            else self.database.transaction(write=True)
        )
        with transaction as repo:
            conn = repo.connection
            if governance_repo is None and user_for_session(conn, token).id != actor:
                raise unauthenticated()
            member = VerificationService._require_role(
                conn, project, actor, write=governance_repo is None
            )
            point = point_for(conn, project, identifier)
            _, reqs, tasks = verification_context(conn, project)
            latest = latest_decisions(conn, project)
            previous = history_rows(conn, project, identifier, 1, 0)
            replay = conn.execute(
                """SELECT actor_id,milestone_id,input,version FROM milestone_confirmations
                   WHERE project_id=? AND request_key=?""",
                (project, key),
            ).fetchone()
            if replay:
                if replay[:3] != (actor, identifier, encode(payload)):
                    raise DomainError("idempotency_conflict", "Ключ связан с другой операцией.")
                item = history_rows(
                    conn, project, identifier, 1, previous[0]["version"] - replay[3]
                )[0]
                return public(
                    item,
                    item["version"] == previous[0]["version"]
                    and is_current(conn, item, tasks, latest, reqs),
                )
            version = previous[0]["version"] if previous else 0
            if body.expected_version != version or str(body.plan_id) != point["plan_id"]:
                raise DomainError("version_conflict", "Обновите основание контрольной точки.")
            required_runs = []
            if point.get("requires_integration_evidence"):
                required_runs = integration_runs(conn, project, identifier, tasks)
            if sorted(str(value) for value in body.integration_run_ids) != required_runs:
                raise DomainError(
                    "integration_evidence_required", "Укажите проверенные запуски точки."
                )
            at = now()
            selections = {item["task_id"]: item for item in payload["tasks"]}
            linked = linked_tasks(point, tasks)
            if set(selections) != linked.keys() or len(selections) != len(payload["tasks"]):
                raise DomainError(
                    "milestone_tasks_mismatch", "Выберите все обязательные задачи.", 422
                )
            self._complete_tasks(repo, project, actor, linked, selections, body, at)
            _, reqs, tasks = verification_context(conn, project)
            for req, decision in body.requirement_decisions.items():
                target = str(req)
                if target not in point["requirement_ids"] or decision.decision != "confirmed":
                    raise DomainError("invalid_milestone_requirement", "Чужое требование.", 422)
                internal_key = str(uuid4())
                decide_requirement(
                    conn,
                    project,
                    actor,
                    member,
                    target,
                    decision,
                    decision.model_dump(mode="json"),
                    internal_key,
                )
            latest = latest_decisions(conn, project)
            confirmations = {}
            versions = payload["requirement_versions"]
            inline = payload["requirement_decisions"]
            if set(versions) != set(point["requirement_ids"]) - inline.keys():
                raise DomainError("requirement_confirmation_required", "Укажите версии требований.")
            for req in point["requirement_ids"]:
                decision = latest.get(req)
                if (
                    not decision
                    or not decision_current(conn, decision, reqs.get(req), tasks)
                    or json.loads(decision["input"])["decision"] != "confirmed"
                    or (req in versions and versions[req] != decision["version"])
                ):
                    raise DomainError(
                        "requirement_confirmation_required", "Проверьте требования точки."
                    )
                confirmations[req] = decision["id"]
            self._check_items(conn, tasks, linked, payload["criteria"], point["readiness_criteria"])
            self._check_items(
                conn, tasks, linked, payload["artifacts"], point["expected_artifacts"]
            )
            if (
                required_runs
                and integration_runs(conn, project, identifier, tasks) != required_runs
            ):
                raise DomainError("integration_evidence_required", "Запуски больше не актуальны.")
            saved = {
                "requirements": confirmations,
                "results": list(selections.values()),
                "integration_runs": required_runs,
            }
            id_ = str(uuid4())
            conn.execute(
                """INSERT INTO milestone_confirmations
                   (id,project_id,plan_id,milestone_id,version,actor_id,membership_id,created_at,
                    basis,input,request_key) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    id_,
                    project,
                    point["plan_id"],
                    identifier,
                    version + 1,
                    actor,
                    member,
                    at,
                    encode(saved),
                    encode(payload),
                    key,
                ),
            )
            record_event(
                conn,
                project,
                actor,
                "milestone_confirmed",
                milestone_id=identifier,
                confirmation_id=id_,
                version=version + 1,
            )
            return public(history_rows(conn, project, identifier, 1, 0)[0], True)

    def _complete_tasks(
        self,
        repo: Repository,
        project: str,
        actor: str,
        linked: dict,
        selections: dict,
        body: MilestoneWrite,
        at: str,
    ) -> None:
        conn = repo.connection
        order = TopologicalSorter(
            {key: set(task["depends_on"]) & linked.keys() for key, task in linked.items()}
        )
        for key in order.static_order():
            task = _require_working_task(conn, project, key)
            selected = selections[key]
            if selected["task_version"] != task["version"]:
                raise DomainError("version_conflict", "Обновите карточки контрольной точки.")
            if proof_is_current(task, selected):
                continue
            if task["confirmation_policy"] != "milestone":
                raise DomainError("milestone_task_result_required", "Завершите обычную задачу.")
            candidate = task | {"confirmation_policy": "evidence"}
            reason = result_denial(candidate, "complete")
            if reason:
                raise DomainError(reason, "Задача не готова к совместному подтверждению.")
            revision = revision_for(conn, project, selected["result_id"])
            if (
                revision["task_id"] != key
                or revision["id"] != task["current_result"]["id"]
                or (revision["version"] != selected["result_version"])
            ):
                raise DomainError("result_version_conflict", "Обновите редакцию задачи.")
            if task["priority"] == "critical":
                validate_signed(conn, task, revision)
            record = repo.get("tasks", key)
            complete_result(conn, task, record, revision, at)
            record_task_change(
                repo,
                record,
                actor,
                "complete",
                at,
                previous_work_status="review",
                reason=body.reason,
                previous_status="review",
                new_status="done",
                links=[{"kind": "result", "id": revision["id"]}],
            )

    @staticmethod
    def _check_items(
        conn: Connection, tasks: dict, linked: dict, checks: list, needed: list
    ) -> None:
        if sorted(check["item"] for check in checks) != sorted(needed):
            raise DomainError(
                "milestone_checks_required", "Проверьте критерии и артефакты точки.", 422
            )
        for check in checks:
            proof = check["proof"]
            task = tasks.get(proof["task_id"])
            if not task or task["id"] not in linked:
                raise DomainError("invalid_evidence", "Нужно доказательство связанной задачи.", 422)
            check_proof(conn, tasks, None, proof)
