"""CAS, approval and scoped technical references."""

import hashlib
import json
import re
from contextlib import nullcontext
from datetime import UTC, datetime
from graphlib import CycleError, TopologicalSorter
from sqlite3 import Connection
from uuid import NAMESPACE_URL, uuid4, uuid5

from backend.api.technical_models import TechnicalApproval, TechnicalWrite
from backend.database.membership import record_event
from backend.database.store import Database, Repository, encode
from backend.services import governance_policy
from backend.services.auth import unauthenticated, user_for_session
from backend.services.errors import DomainError, not_found
from backend.services.planning import _acting_member
from backend.services.projects import now
from backend.services.task_results import evidence_rows, evidence_usable, revision_for
from backend.services.technical_state import (
    VERSION_LINKS,
    annotation_results,
    current_resources,
    latest_run,
    revision,
    rows,
    run_basis_current,
    version_links_current,
)
from backend.services.verification import verification_context

SECRET = re.compile(
    r"(?i)(?:api[_ -]?key|token|password|secret|authorization)\s*[:=]\s*[^\s,;]+"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----|bearer\s+eyJ"
)
MAX_RESOURCES = 200
MAX_REVISIONS = 50
MAX_BYTES = 64 * 1024


def digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def workspace_id(project: str) -> str:
    return str(uuid5(NAMESPACE_URL, f"hakai/workspace/{project}"))


def resource_history(
    conn: Connection, project: str, resource: str, limit: int, offset: int
) -> list:
    return rows(
        conn,
        "WHERE project_id=? AND resource_id=? ORDER BY version DESC LIMIT ? OFFSET ?",
        (project, resource, limit, offset),
    )


def active_owner(conn: Connection, project: str, member: str) -> bool:
    return (
        conn.execute(
            """SELECT 1 FROM project_memberships WHERE project_id=? AND id=? AND state='active'
           AND role IN ('teamlead','member')""",
            (project, member),
        ).fetchone()
        is not None
    )


def require_access(
    conn: Connection, project: str, actor: str, *, decision: bool = False
) -> tuple[str, str]:
    member, role = _acting_member(conn, project, actor)
    if role == "mentor":
        if (
            decision
            and "architecture" in governance_policy.mentor_scope(conn, project, actor).actions
        ):
            return member, role
        raise DomainError("forbidden", "Технические материалы доступны рабочей команде.", 403)
    return member, role


def check_text(data: object) -> str:
    text = encode(data)
    if len(text.encode()) > MAX_BYTES:
        raise DomainError("technical_resource_limit", "Превышен размер технической записи.", 413)
    if SECRET.search(text):
        raise DomainError(
            "technical_secret", "Сохраните только наименование и способ настройки.", 422
        )
    return text


def require_unique(items: list) -> None:
    if len(items) != len(set(items)):
        raise DomainError("duplicate_technical_reference", "Связи должны быть уникальны.", 422)


def proof_material(conn: Connection, project: str, proof: dict, task_ids=None) -> list[dict]:
    result = revision_for(conn, project, proof["result_id"])
    if (
        result["task_id"] != proof["task_id"]
        or result["version"] != proof["result_version"]
        or (task_ids is not None and proof["task_id"] not in task_ids)
    ):
        raise DomainError("invalid_evidence", "Выберите материалы этой редакции.", 422)
    selected = set(proof["evidence_ids"])
    require_unique(proof["evidence_ids"])
    materials = {
        row["id"]: json.loads(row["material"])
        for row in evidence_rows(conn, result["id"])
        if row["criterion_id"] == proof["criterion_id"]
    }
    if selected - materials.keys() or not all(
        evidence_usable(materials[item]) for item in selected
    ):
        raise DomainError("invalid_evidence", "Нужны доступные доказательства этого критерия.", 422)
    return [materials[item] for item in sorted(selected)]


def check_references(conn: Connection, project: str, data: dict, resource: str) -> None:
    kind = data["kind"]
    active = current_resources(conn, project)
    by_id = {item["id"]: item for item in active}
    by_resource = {item["resource_id"]: item for item in active}
    for owner in ("owner_id", "integration_owner_id"):
        if owner in data and not active_owner(conn, project, data[owner]):
            raise DomainError("invalid_technical_owner", "Назначьте действующего участника.", 422)
    for field, associated in VERSION_LINKS.items():
        values = data.get(field, [])
        require_unique(values)
        if any(value not in by_id or by_id[value]["kind"] != associated for value in values):
            raise DomainError("technical_revision_stale", "Укажите действующие редакции.", 409)
    if not version_links_current(data, by_id):
        raise DomainError("technical_revision_stale", "Устарело вложенное техническое основание.")
    fields = {"components": "component", "providers": "component", "consumers": "component"}
    if kind == "component":
        fields["dependencies"] = kind
    for field, associated in fields.items():
        values = data.get(field, [])
        require_unique(values)
        if any(
            value not in by_resource or by_resource[value]["kind"] != associated for value in values
        ):
            raise DomainError("invalid_technical_link", "Выберите ресурс в этом проекте.", 422)
    if kind == "component":
        graph = {
            item["resource_id"]: item["data"]["dependencies"]
            for item in active
            if item["kind"] == kind
        }
        graph[resource] = data["dependencies"]
        try:
            tuple(TopologicalSorter(graph).static_order())
        except CycleError as error:
            raise DomainError("technical_dependency_cycle", "Связи образуют цикл.", 422) from error
    if data.get("component_id") and (
        data["component_id"] not in by_resource
        or by_resource[data["component_id"]]["kind"] != "component"
    ):
        raise DomainError("invalid_technical_link", "Компонент не найден.", 422)
    for task in data.get("task_ids", []):
        if not conn.execute(
            "SELECT 1 FROM plan_tasks WHERE project_id=? AND task_id=?", (project, task)
        ).fetchone():
            raise DomainError("invalid_technical_task", "Нужна рабочая задача проекта.", 422)
    if data.get("proof"):
        proof_material(conn, project, data["proof"])
    if kind == "scenario":
        if any(
            by_id[id_]["resource_id"] == resource for id_ in data["dependency_scenario_revisions"]
        ):
            raise DomainError("technical_dependency_cycle", "Сценарий зависит от самого себя.", 422)
        workspace = by_resource.get(workspace_id(project))
        if not workspace or not active_owner(
            conn, project, workspace["data"]["integration_owner_id"]
        ):
            raise DomainError(
                "integration_owner_required",
                "Утвердите контекст с ответственным за интеграцию.",
                409,
            )
        point = conn.execute(
            "SELECT data FROM plan_milestones WHERE project_id=? AND id=?",
            (project, data["milestone_id"]),
        ).fetchone()
        if not point or not json.loads(point[0]).get("requires_integration_evidence"):
            raise DomainError(
                "integration_point_required", "Нужна интеграционная точка плана.", 422
            )
        point_data = json.loads(point[0])
        deadline = datetime.fromisoformat(data["deadline"])
        if deadline > datetime.fromisoformat(point_data["due_at"]):
            raise DomainError("integration_deadline", "Срок сценария позже контрольной точки.", 422)
        for card in data["task_ids"]:
            linked = conn.execute(
                """SELECT t.data FROM tasks t JOIN plan_tasks p ON p.task_id=t.id
                   WHERE p.project_id=? AND p.task_id=? AND p.milestone_id=?""",
                (project, card, data["milestone_id"]),
            ).fetchone()
            if not linked or json.loads(linked[0])["priority"] != "critical":
                raise DomainError(
                    "critical_integration_task_required",
                    "Свяжите критические задачи этой точки.",
                    422,
                )
            card_data = json.loads(linked[0])
            if datetime.fromisoformat(card_data["planned_end"]) > deadline:
                raise DomainError(
                    "integration_deadline", "Срок сценария раньше окончания задачи.", 422
                )
        if len(data["component_revisions"]) < 2:
            raise DomainError(
                "integration_components_required", "Укажите минимум два компонента.", 422
            )
        editions = [by_id[key]["data"] for key in data["artifact_revisions"]]
        components = {by_id[key]["resource_id"] for key in data["component_revisions"]}
        if not components <= set(workspace["data"]["components"]):
            raise DomainError(
                "integration_component_scope", "Укажите компоненты рабочего пространства.", 422
            )
        for edition in editions:
            if edition["component_id"] and edition["component_id"] not in components:
                raise DomainError(
                    "integration_artifact_mismatch", "Артефакт другого компонента.", 422
                )
        covered = {edition["component_id"] for edition in editions if edition["component_id"]}
        for edition in editions:
            if edition["resource_type"] in {"build", "demonstration", "prototype"}:
                covered.update(by_id[key]["resource_id"] for key in edition["component_revisions"])
        if not components <= covered:
            raise DomainError(
                "integration_artifact_mismatch", "Нужны версии материалов всех компонентов.", 422
            )
        for key in data["contract_revisions"]:
            contract = by_id[key]["data"]
            if not set(contract["providers"] + contract["consumers"]) <= components:
                raise DomainError(
                    "integration_contract_mismatch", "Контракт других компонентов.", 422
                )
    if kind == "run":
        check_run(conn, project, data, by_id)


def check_run(conn: Connection, project: str, data: dict, by_id: dict) -> None:
    if datetime.fromisoformat(data["executed_at"]) > datetime.now(UTC):
        raise DomainError("integration_run_in_future", "Укажите время фактического запуска.", 422)
    definition = by_id.get(data["scenario_revision_id"])
    if not definition or definition["kind"] != "scenario":
        raise DomainError("integration_scenario_stale", "Укажите действующий сценарий.", 409)
    scenario = definition["data"]
    if any(
        set(data[field]) != set(scenario[field])
        for field in ("component_revisions", "contract_revisions", "artifact_revisions")
    ):
        raise DomainError("integration_versions_mismatch", "Версии не совпадают со сценарием.", 422)
    if data["build_revision_id"]:
        build = by_id.get(data["build_revision_id"])
        if (
            not build
            or build["kind"] != "artifact"
            or build["data"]["resource_type"] not in {"build", "demonstration", "prototype"}
        ):
            raise DomainError("invalid_build", "Зарегистрируйте версию сборки.", 422)
        for field in ("component_revisions", "contract_revisions"):
            if set(build["data"][field]) != set(data[field]):
                raise DomainError("integration_versions_mismatch", "Версии сборки расходятся.", 422)
    supplied = set()
    for proof in data["proofs"]:
        proof_material(conn, project, proof, scenario["task_ids"])
        supplied.add(proof["task_id"])
    if not set(scenario["task_ids"]) <= supplied:
        raise DomainError(
            "integration_proof_required", "Приложите доказательства по связанным задачам.", 422
        )


def phase_view(conn: Connection, row: dict, active: list[dict], tasks: dict) -> dict:
    data = row["data"]
    by_id = {item["id"]: item for item in active}
    current = row["state"] == "approved" and version_links_current(data, by_id)
    if row["kind"] == "binding" and data["result_id"] in annotation_results(
        conn, row["project_id"]
    ):
        current = False
    status = None
    if row["kind"] == "run":
        latest = latest_run(by_id, data["scenario_revision_id"])
        current = bool(
            current
            and latest
            and latest["id"] == row["id"]
            and run_basis_current(row, by_id, tasks)
        )
        status = (
            "pending"
            if row["state"] == "draft"
            else (
                "needs_review"
                if not current
                else "verified"
                if row["approval_input"]["outcome"] == "passed"
                else "failed"
            )
        )
    elif row["kind"] == "scenario":
        latest = latest_run(by_id, row["id"])
        status = "prepared"
        if row["state"] != "draft" and not current:
            status = "needs_review"
        elif latest is not None:
            status = (
                ("verified" if latest["approval_input"]["outcome"] == "passed" else "failed")
                if run_basis_current(latest, by_id, tasks)
                else "needs_review"
            )
        elif conn.execute(
            """SELECT 1 FROM technical_revisions WHERE project_id=? AND kind='run' AND state='draft'
               AND json_extract(data,'$.scenario_revision_id')=? LIMIT 1""",
            (row["project_id"], row["id"]),
        ).fetchone():
            status = "pending"
    elif row["kind"] == "artifact":
        status = "registered"
        for item in active:
            if (
                item["kind"] == "run"
                and item["approval_input"]["outcome"] == "passed"
                and (
                    row["id"] in item["data"]["artifact_revisions"]
                    or row["id"] == item["data"]["build_revision_id"]
                )
                and latest_run(by_id, item["data"]["scenario_revision_id"]) == item
                and run_basis_current(item, by_id, tasks)
            ):
                status = "verified"
    owner = data.get("owner_id") or data.get("integration_owner_id")
    fingerprint = None
    if row["kind"] == "contract" and (data["inline_spec"] or data["http"]):
        fingerprint = digest(data)
    checked_hash = None
    if row["kind"] == "artifact" and data["proof"]:
        materials = proof_material(conn, row["project_id"], data["proof"])
        if len(materials) == 1:
            checked_hash = materials[0].get("sha256")
    return {key: value for key, value in row.items() if key not in {"kind", "approval_input"}} | {
        "fingerprint": fingerprint,
        "current": current,
        "verification": status,
        "decision": row["approval_input"],
        "evidence_sha256": checked_hash,
        "owner_needs_assignment": not active_owner(conn, row["project_id"], owner)
        if owner
        else None,
    }


def linked_owner(conn: Connection, project: str, active: dict, member: str) -> bool:
    data = active["data"]
    ids = {data.get("owner_id"), data.get("integration_owner_id")}
    if data.get("component_id"):
        for item in current_resources(conn, project):
            if item["resource_id"] == data["component_id"]:
                ids.add(item["data"].get("owner_id"))
    return member in ids


class TechnicalService:
    def __init__(self, database: Database) -> None:
        self.database = database

    def _active_context(self, conn: Connection, project: str) -> tuple[list, dict]:
        resources = current_resources(conn, project)
        _, _, tasks = verification_context(conn, project)
        return resources, tasks

    def overview(self, project: str, actor: str, kind: str | None, limit: int, offset: int) -> dict:
        with self.database.transaction() as repo:
            conn = repo.connection
            require_access(conn, project, actor, decision=True)
            active, tasks = self._active_context(conn, project)
            history = resource_history(conn, project, workspace_id(project), 1, 0)
            workspace = next((item for item in active if item["kind"] == "workspace"), None)
            listing = rows(
                conn,
                """AS r WHERE project_id=? AND (? IS NULL OR kind=?) AND
                   r.version=(SELECT max(p.version) FROM technical_revisions p
                     WHERE p.project_id=r.project_id AND p.resource_id=r.resource_id)
                   ORDER BY r.rowid DESC LIMIT ? OFFSET ?""",
                (project, kind, kind, limit, offset),
            )
            return {
                "workspace": phase_view(conn, workspace, active, tasks) if workspace else None,
                "candidate": head(history[0])
                if history and history[0]["state"] == "draft"
                else None,
                "resources": [head(item) for item in listing],
                "context_fingerprint": digest(
                    [
                        item["id"]
                        for item in active
                        if item["kind"] in {"workspace", "component", "artifact", "contract"}
                    ]
                ),
            }

    def detail(self, project: str, actor: str, id_: str) -> dict:
        with self.database.transaction() as repo:
            conn = repo.connection
            _, role = require_access(conn, project, actor, decision=True)
            active, tasks = self._active_context(conn, project)
            item = revision(conn, project, id_)
            if (
                role == "mentor"
                and item not in active
                and resource_history(conn, project, item["resource_id"], 1, 0)[0]["id"] != id_
            ):
                raise not_found("Редакция технического ресурса")
            return phase_view(conn, item, active, tasks)

    def history(self, project: str, actor: str, id_: str, limit: int, offset: int) -> list:
        with self.database.transaction() as repo:
            conn = repo.connection
            require_access(conn, project, actor)
            active, tasks = self._active_context(conn, project)
            return [
                phase_view(conn, row, active, tasks)
                for row in resource_history(conn, project, id_, limit, offset)
            ]

    def mutate(
        self,
        project: str,
        actor: str,
        key: str,
        token: str | None,
        body: TechnicalWrite | TechnicalApproval,
        resource: str | None = None,
        *,
        governance_repo: Repository | None = None,
    ) -> dict:
        payload = body.model_dump(mode="json")
        request = check_text({"resource": resource, "payload": payload})
        transaction = (
            nullcontext(governance_repo)
            if governance_repo
            else self.database.transaction(write=True)
        )
        with transaction as repo:
            conn = repo.connection
            if governance_repo is None and user_for_session(conn, token).id != actor:
                raise unauthenticated()
            if governance_repo is not None and isinstance(body, TechnicalApproval):
                member, role = _acting_member(conn, project, actor)
            else:
                member, role = require_access(conn, project, actor)
            target = resource
            if isinstance(body, TechnicalWrite):
                if body.data.kind == "workspace":
                    target = workspace_id(project)
                    if resource and resource != target:
                        raise not_found("Техническое пространство")
                if body.data.kind == "binding":
                    target = str(
                        uuid5(NAMESPACE_URL, f"hakai/result/{body.data.result_id}/binding")
                    )
                    if resource and resource != target:
                        raise not_found("Связь результата")
            prior = resource_history(conn, project, target, 1, 0) if target else []
            active = next(
                (
                    item
                    for item in current_resources(conn, project)
                    if item["resource_id"] == target
                ),
                None,
            )
            if governance_repo is None or not isinstance(body, TechnicalApproval):
                if isinstance(body, TechnicalApproval):
                    governance_policy.require_direct(conn, project, actor)
                self._authorize(
                    conn,
                    project,
                    actor,
                    role,
                    member,
                    body,
                    active or (prior[0] if prior else None),
                )
            replay = conn.execute(
                "SELECT actor_id,input,receipt FROM technical_requests "
                "WHERE project_id=? AND key=?",
                (project, key),
            ).fetchone()
            if replay:
                if tuple(replay[:2]) != (actor, request):
                    raise DomainError("idempotency_conflict", "Ключ связан с другой операцией.")
                return json.loads(replay[2])
            version = prior[0]["version"] if prior else 0
            if body.expected_version != version or (resource and not prior):
                raise DomainError("version_conflict", "Перечитайте текущую версию ресурса.")
            at = now()
            if isinstance(body, TechnicalApproval):
                result = self._approve(conn, project, actor, prior[0], body, payload, at)
            else:
                result = self._write(
                    conn, project, actor, target or str(uuid4()), prior, payload, at
                )
            conn.execute(
                "INSERT INTO technical_requests VALUES (?,?,?,?,?)",
                (project, key, actor, request, encode(result)),
            )
            record_event(
                conn,
                project,
                actor,
                "technical_resource_changed",
                resource_id=result["resource_id"],
                revision_id=result["id"],
                version=result["version"],
                state=result["state"],
            )
            return result

    @staticmethod
    def _authorize(conn, project, actor, role, member, body, item) -> None:
        if isinstance(body, TechnicalApproval):
            if role != "teamlead":
                raise DomainError("forbidden", "Требуются полномочия тимлида.", 403)
            return
        data = body.model_dump(mode="json")["data"]
        if data["kind"] == "binding":
            result = revision_for(conn, project, data["result_id"])
            if role == "teamlead" or result["author_id"] == actor:
                return
        elif governance_policy.can_prepare(conn, project, actor):
            return
        elif item and not (item["state"] == "draft" and item["author_id"] != actor):
            if linked_owner(conn, project, item, member):
                fields = ("owner_id", "integration_owner_id", "component_id")
                if all(data.get(field) == item["data"].get(field) for field in fields):
                    return
        elif not item and data["kind"] == "artifact" and data["component_id"]:
            component = next(
                (
                    entry
                    for entry in current_resources(conn, project)
                    if entry["kind"] == "component" and entry["resource_id"] == data["component_id"]
                ),
                None,
            )
            if component and component["data"]["owner_id"] == member:
                return
        elif not item and data["kind"] == "run":
            scenario = revision(conn, project, data["scenario_revision_id"], "scenario")
            if scenario["state"] == "approved" and scenario["data"]["owner_id"] == member:
                return
        raise DomainError("forbidden", "Недостаточно полномочий для записи.", 403)

    @staticmethod
    def _write(conn, project, actor, resource, prior, payload, at) -> dict:
        data = payload["data"]
        kind = data["kind"]
        if prior and (prior[0]["kind"] != kind or kind in {"binding", "run"}):
            raise DomainError(
                "technical_resource_immutable", "Ресурс нельзя заменить этой редакцией."
            )
        version = prior[0]["version"] + 1 if prior else 1
        if version > MAX_REVISIONS or (
            not prior
            and conn.execute(
                "SELECT count(DISTINCT resource_id) FROM technical_revisions WHERE project_id=?",
                (project,),
            ).fetchone()[0]
            >= MAX_RESOURCES
        ):
            raise DomainError(
                "technical_resource_limit", "Достигнут лимит технических записей.", 413
            )
        check_references(conn, project, data, resource)
        if kind == "binding":
            result = revision_for(conn, project, data["result_id"])
            if result["closed_at"]:
                raise DomainError("result_version_conflict", "Историческая редакция закрыта.")
            if result["submitted_at"] and not result["completed_at"]:
                raise DomainError(
                    "result_version_conflict", "Связи проверяемой редакции сохранены."
                )
            if result["completed_at"] and any(
                revision(conn, project, id_)["approved_at"] > result["submitted_at"]
                for field in ("component_revisions", "artifact_revisions", "contract_revisions")
                for id_ in data[field]
            ):
                raise DomainError(
                    "technical_revision_stale", "Редакция утверждена после передачи результата."
                )
        state = "approved" if kind == "binding" else "draft"
        id_ = str(uuid4())
        if prior and prior[0]["state"] == "draft":
            conn.execute(
                "UPDATE technical_revisions SET state='superseded' WHERE id=?", (prior[0]["id"],)
            )
        conn.execute(
            """INSERT INTO technical_revisions
               (id,project_id,resource_id,kind,version,state,author_id,created_at,data,reason)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (
                id_,
                project,
                resource,
                kind,
                version,
                state,
                actor,
                at,
                encode(data),
                payload["reason"],
            ),
        )
        return {"id": id_, "resource_id": resource, "version": version, "state": state}

    @staticmethod
    def _approve(conn, project, actor, row, body, payload, at) -> dict:
        if row["id"] != str(body.revision_id) or row["state"] != "draft":
            raise DomainError("technical_revision_stale", "Выберите последнюю черновую редакцию.")
        data = row["data"]
        check_references(conn, project, data, row["resource_id"])
        if row["kind"] == "run":
            if not body.outcome or not body.method or data["source"] != "human":
                raise DomainError(
                    "human_integration_review_required", "Нужно фактическое решение.", 422
                )
            _, _, tasks = verification_context(conn, project)
            by_id = {item["id"]: item for item in current_resources(conn, project)}
            if not run_basis_current(row, by_id, tasks):
                raise DomainError("integration_context_stale", "Основания проверки устарели.")
            if body.outcome == "passed" and data["errors"]:
                raise DomainError(
                    "integration_observed_errors", "Ошибки требуют повторной проверки.", 422
                )
            if body.outcome == "passed" and not any(
                any(
                    item["kind"] == "check_log"
                    or item["source"] == "human_check"
                    or item.get("sha256")
                    for item in proof_material(conn, project, proof)
                )
                for proof in data["proofs"]
            ):
                raise DomainError("integration_proof_required", "Нужен лог или свидетельство.", 422)
        elif body.outcome or body.method:
            raise DomainError(
                "invalid_technical_approval", "Решение относится только к запуску.", 422
            )
        conn.execute(
            "UPDATE technical_revisions SET state='superseded' "
            "WHERE project_id=? AND resource_id=? AND state='approved'",
            (project, row["resource_id"]),
        )
        conn.execute(
            """UPDATE technical_revisions SET state='approved',approved_by=?,approved_at=?,
               approval_reason=?,approval_input=? WHERE id=?""",
            (actor, at, body.reason, encode(payload), row["id"]),
        )
        return {
            "id": row["id"],
            "resource_id": row["resource_id"],
            "version": row["version"],
            "state": "approved",
        }


def head(item: dict) -> dict:
    return {
        "resource_id": item["resource_id"],
        "revision_id": item["id"],
        "name": item["data"]["name"],
        "kind": item["kind"],
        "version": item["version"],
        "state": item["state"],
    }


def resource_state(service: TechnicalService, project: str, actor: str, resource: str) -> dict:
    with service.database.transaction() as repo:
        conn = repo.connection
        require_access(conn, project, actor, decision=True)
        active, tasks = service._active_context(conn, project)
        history = resource_history(conn, project, resource, 1, 0)
        if not history:
            raise not_found("Технический ресурс")
        current = next((item for item in active if item["resource_id"] == resource), None)
        candidate = history[0] if history[0]["state"] == "draft" else None
        return {
            "approved": phase_view(conn, current, active, tasks) if current else None,
            "candidate": phase_view(conn, candidate, active, tasks) if candidate else None,
        }


def impact(service: TechnicalService, project: str, actor: str, id_: str) -> dict:
    with service.database.transaction() as repo:
        conn = repo.connection
        require_access(conn, project, actor)
        target = revision(conn, project, id_)
        active, tasks = service._active_context(conn, project)
        history = resource_history(conn, project, target["resource_id"], MAX_REVISIONS, 0)
        editions = {item["id"] for item in history if item["state"] != "draft"}
        data = target["data"]
        components = set(data.get("providers", []) + data.get("consumers", []))
        if target["kind"] == "component":
            components.add(target["resource_id"])
        task_ids = set(data.get("task_ids", []))
        result_ids, scenario_ids, milestone_ids = set(), set(), set()
        affected_versions = set(editions)
        changed = True
        while changed:
            before = len(affected_versions)
            for item in active:
                if any(
                    affected_versions.intersection(item["data"].get(field, []))
                    for field in VERSION_LINKS
                ):
                    affected_versions.add(item["id"])
            changed = len(affected_versions) != before
        for item in active:
            body = item["data"]
            linked = item["id"] in affected_versions
            if item["kind"] == "binding" and linked:
                result_ids.add(body["result_id"])
                item_result = revision_for(conn, project, body["result_id"])
                task_ids.add(item_result["task_id"])
            if item["kind"] == "contract" and linked:
                components.update(body["providers"] + body["consumers"])
                task_ids.update(body["task_ids"])
            if item["kind"] == "scenario" and linked:
                scenario_ids.add(item["resource_id"])
                milestone_ids.add(body["milestone_id"])
                task_ids.update(body["task_ids"])
        task_ids.update(
            child
            for key in list(task_ids)
            if key in tasks
            for child in tasks[key]["execution"]["downstream_task_ids"]
        )
        for key in task_ids:
            if key not in tasks:
                continue
            card = tasks[key]
            if card["milestone_id"]:
                milestone_ids.add(card["milestone_id"])
            if current := card.get("result"):
                result_ids.add(current["id"])
        context = {
            "revision_id": id_,
            "component_ids": sorted(components),
            "task_ids": sorted(task_ids),
            "result_ids": sorted(result_ids),
            "scenario_ids": sorted(scenario_ids),
            "milestone_ids": sorted(milestone_ids),
            "requirement_ids": sorted(
                {
                    requirement
                    for key in task_ids
                    if key in tasks
                    for requirement in tasks[key]["requirement_ids"]
                }
            ),
        }
        relevant = [
            item["id"]
            for item in active
            if item["resource_id"] in components | scenario_ids or item["id"] in editions
        ]
        return context | {"context_fingerprint": digest([context, relevant])}
