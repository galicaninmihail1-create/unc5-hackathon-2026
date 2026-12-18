"""Verification of specific requirements against current working results."""

import hashlib
import json
from collections import defaultdict
from sqlite3 import Connection
from uuid import uuid4

from backend.api.verification_models import RequirementDecisionWrite
from backend.database.membership import record_event
from backend.database.planning import basis, plan_version
from backend.database.store import Database, encode
from backend.services import governance_policy
from backend.services.auth import unauthenticated, user_for_session
from backend.services.errors import DomainError, not_found
from backend.services.launch import requirements
from backend.services.plan_impact import _requirement_signature
from backend.services.planning import _acting_member, _review_tasks
from backend.services.projects import now
from backend.services.task_results import (
    effective_reviews,
    evidence_rows,
    evidence_usable,
    review_rows,
    rows,
)
from backend.services.technical_state import integration_runs


def requirements_for_verification(conn: Connection, project: str) -> tuple[str | None, dict]:
    row = conn.execute(
        """SELECT id FROM requirement_revisions WHERE project_id=? AND kind='approved'
           ORDER BY draft_version DESC LIMIT 1""",
        (project,),
    ).fetchone()
    revision = row[0] if row else None
    reqs = requirements(conn, project, {"requirements_id": revision}) if revision else {}
    walking = set(reqs)
    signatures = {key: _requirement_signature(item) for key, item in reqs.items()}
    for previous, raw in conn.execute(
        """SELECT id,items FROM requirement_revisions WHERE project_id=? AND kind='approved'
           ORDER BY draft_version DESC""",
        (project,),
    ):
        if not walking:
            break
        historical = {
            item["id"]: item for item in json.loads(raw) if item["review_status"] == "confirmed"
        }
        for key in list(walking):
            if _requirement_signature(historical.get(key)) != signatures[key]:
                walking.remove(key)
            else:
                reqs[key]["verification_epoch"] = previous
    return revision, reqs


def verification_context(conn: Connection, project: str) -> tuple[str | None, dict, dict]:
    revision, reqs = requirements_for_verification(conn, project)
    approved = plan_version(conn, project, state="approved")
    tasks, _ = (
        _review_tasks(conn, project, approved, basis(conn, project)) if approved else ([], None)
    )
    return revision, reqs, {task["id"]: task for task in tasks}


def requirement_fingerprint(item: dict) -> str:
    return hashlib.sha256(
        encode([_requirement_signature(item), item["verification_epoch"]]).encode()
    ).hexdigest()


def proof_is_current(task: dict | None, proof: dict) -> bool:
    result = task and task.get("result")
    return bool(
        result
        and result["confirmation_current"]
        and result["id"] == proof["result_id"]
        and result["version"] == proof["result_version"]
    )


def decision_current(conn: Connection, record: dict, item: dict | None, tasks: dict) -> bool:
    if item is None:
        return False
    saved = json.loads(record["basis"])
    for point, run_ids in saved.get("integration_runs", {}).items():
        try:
            if integration_runs(conn, record["project_id"], point, tasks) != run_ids:
                return False
        except DomainError:
            return False
    return saved["requirement"] == requirement_fingerprint(item) and all(
        proof_is_current(tasks.get(proof["task_id"]), proof) for proof in saved["proofs"]
    )


def matches(conn: Connection, project: str) -> list[dict]:
    return rows(
        conn,
        """SELECT r.* FROM requirement_confirmations r WHERE r.project_id=?
           AND r.version=(SELECT max(p.version) FROM requirement_confirmations p
               WHERE p.project_id=r.project_id AND p.requirement_id=r.requirement_id)""",
        (project,),
    )


def requirement_history(
    conn: Connection,
    project: str,
    requirement: str,
    limit: int,
    offset: int = 0,
) -> list[dict]:
    return rows(
        conn,
        """SELECT * FROM requirement_confirmations
                 WHERE project_id=? AND requirement_id=? ORDER BY version DESC LIMIT ? OFFSET ?""",
        (project, requirement, limit, offset),
    )


def decision_view(item: dict, current: bool) -> dict:
    public = {
        key: value
        for key, value in item.items()
        if key
        not in {
            "basis",
            "input",
            "request_key",
        }
    }
    return json.loads(item["input"]) | public | {"current": current}


def check_proof(conn: Connection, tasks: dict, requirement: str | None, proof: dict) -> None:
    task = tasks.get(proof["task_id"])
    if (
        not task
        or (requirement is not None and requirement not in task["requirement_ids"])
        or not proof_is_current(task, proof)
    ):
        raise DomainError("requirement_proof_stale", "Нужен актуальный связанный результат.")
    review = effective_reviews(review_rows(conn, proof["result_id"])).get(proof["criterion_id"])
    if not review or review["decision"] != "confirmed":
        raise DomainError(
            "invalid_criterion", "Укажите проверенный критерий этого результата.", 422
        )
    materials = {
        row["id"]
        for row in evidence_rows(conn, proof["result_id"])
        if row["criterion_id"] == proof["criterion_id"]
        and evidence_usable(json.loads(row["material"]))
    }
    selected = set(proof["evidence_ids"])
    if len(selected) != len(proof["evidence_ids"]) or selected - materials:
        raise DomainError("invalid_evidence", "Укажите доказательства этой задачи и критерия.", 422)


def latest_decisions(conn: Connection, project: str) -> dict:
    latest = {}
    for record in matches(conn, project):
        latest.setdefault(record["requirement_id"], record)
    return latest


def requirement_states(
    conn: Connection, reqs: dict, tasks: dict, latest: dict, selected: list[str] | None = None
) -> dict:
    linked = defaultdict(list)
    for task in tasks.values():
        for requirement in task["requirement_ids"]:
            linked[requirement].append(task)
    items = {}
    for requirement in reqs if selected is None else selected:
        item, related = reqs[requirement], linked[requirement]
        record = latest.get(requirement)
        if record and decision_current(conn, record, item, tasks):
            state = json.loads(record["input"])["decision"]
        elif record or any(
            task["execution"]["work_status"] in {"done", "review"} for task in related
        ):
            state = "needs_review"
        elif any(task["execution"]["work_status"] == "in_progress" for task in related):
            state = "in_progress"
        else:
            state = "planned" if related else "unplanned"
        items[requirement] = {
            "requirement_id": requirement,
            "description": item["description"],
            "mandatory": item["mandatory"],
            "state": state,
            "version": record["version"] if record else 0,
            "task_ids": [task["id"] for task in related],
            "decision_id": record["id"] if record else None,
        }
    return items


class VerificationService:
    def __init__(self, database: Database) -> None:
        self.database = database

    def summary(self, project: str, actor: str, limit: int, offset: int) -> dict:
        with self.database.transaction() as repo:
            conn = repo.connection
            self._require_role(conn, project, actor)
            revision, reqs, tasks = verification_context(conn, project)
            items = requirement_states(
                conn,
                reqs,
                tasks,
                latest_decisions(conn, project),
                list(reqs)[offset : offset + limit],
            )
            return {
                "revision_id": revision,
                "items": [item | {"revision_id": revision} for item in items.values()],
            }

    def history(self, project: str, actor: str, requirement: str, limit: int, offset: int) -> list:
        with self.database.transaction() as repo:
            conn = repo.connection
            self._require_role(conn, project, actor)
            if not conn.execute(
                "SELECT 1 FROM requirement_ids WHERE id=? AND project_id=?", (requirement, project)
            ).fetchone():
                raise not_found("Требование")
            _, reqs, tasks = verification_context(conn, project)
            return [
                decision_view(
                    record,
                    index == 0
                    and offset == 0
                    and decision_current(conn, record, reqs.get(requirement), tasks),
                )
                for index, record in enumerate(
                    requirement_history(conn, project, requirement, limit, offset)
                )
            ]

    def decide(
        self,
        project: str,
        actor: str,
        requirement: str,
        body: RequirementDecisionWrite,
        key: str,
        token: str | None,
    ) -> dict:
        payload = body.model_dump(mode="json")
        with self.database.transaction(write=True) as repo:
            conn = repo.connection
            if user_for_session(conn, token).id != actor:
                raise unauthenticated()
            member = self._require_role(conn, project, actor, write=True)
            return decide_requirement(conn, project, actor, member, requirement, body, payload, key)

    @staticmethod
    def _require_role(conn: Connection, project: str, actor: str, *, write: bool = False) -> str:
        member, role = _acting_member(conn, project, actor)
        if role == "mentor" or (write and role != "teamlead"):
            raise DomainError("forbidden", "Недостаточно полномочий для проверки требований.", 403)
        if write:
            governance_policy.require_direct(conn, project, actor)
        return member


def decide_requirement(
    conn: Connection,
    project: str,
    actor: str,
    member: str,
    requirement: str,
    body: RequirementDecisionWrite,
    payload: dict,
    key: str,
) -> dict:
    revision, reqs, tasks = verification_context(conn, project)
    existing = requirement_history(conn, project, requirement, 1)
    replay = conn.execute(
        """SELECT requirement_id,actor_id,input FROM requirement_confirmations
           WHERE project_id=? AND request_key=?""",
        (project, key),
    ).fetchone()
    if replay:
        if replay != (requirement, actor, encode(payload)):
            raise DomainError("idempotency_conflict", "Ключ связан с другим решением.")
        record = rows(
            conn,
            "SELECT * FROM requirement_confirmations WHERE project_id=? AND request_key=?",
            (project, key),
        )[0]
        return decision_view(
            record,
            record["id"] == existing[0]["id"]
            and decision_current(conn, record, reqs.get(requirement), tasks),
        )
    if str(body.revision_id) != revision:
        raise DomainError("requirement_revision_stale", "Укажите действующую редакцию.")
    if requirement not in reqs:
        raise not_found("Требование")
    version = existing[0]["version"] if existing else 0
    if body.expected_version != version:
        raise DomainError("version_conflict", "Обновите версию подтверждения.")
    proofs = payload["proofs"]
    if body.decision == "confirmed" and not proofs:
        raise DomainError("requirement_proof_required", "Приложите доказательства.", 422)
    for proof in proofs:
        check_proof(conn, tasks, requirement, proof)
    linked_points = {}
    if body.decision == "confirmed":
        for proof in proofs:
            point = tasks[proof["task_id"]]["milestone_id"]
            if (
                point
                and point not in linked_points
                and conn.execute(
                    """SELECT 1 FROM plan_milestones WHERE project_id=? AND id=?
                   AND json_extract(data,'$.requires_integration_evidence')=1""",
                    (project, point),
                ).fetchone()
            ):
                linked_points[point] = integration_runs(conn, project, point, tasks)
    snapshot = {
        "requirement": requirement_fingerprint(reqs[requirement]),
        "proofs": proofs,
        "integration_runs": linked_points,
    }
    id_, at = str(uuid4()), now()
    conn.execute(
        """INSERT INTO requirement_confirmations
           (id,project_id,requirement_id,revision_id,version,actor_id,membership_id,created_at,
            basis,input,request_key) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (
            id_,
            project,
            requirement,
            revision,
            version + 1,
            actor,
            member,
            at,
            encode(snapshot),
            encode(payload),
            key,
        ),
    )
    record_event(
        conn,
        project,
        actor,
        "requirement_verification_recorded",
        requirement_id=requirement,
        confirmation_id=id_,
        version=version + 1,
    )
    return decision_view(requirement_history(conn, project, requirement, 1)[0], True)
