"""Read-only, version-bound task instructions and report contract for BE-009.4."""

import hashlib
from sqlite3 import Connection

from backend.ai.hako_context import check_material, select_fields
from backend.ai.hako_tools import resolve_tool
from backend.database.store import encode
from backend.services import sync_feed
from backend.services.errors import DomainError, not_found
from backend.services.planning import _require_working_task
from backend.services.task_execution import can_execute
from backend.services.technical_state import task_technical_basis

_REPORT_FIELDS = (
    "goal",
    "actual_result",
    "changed_files",
    "decisions",
    "checks_run",
    "compatibility",
    "limitations",
    "next_actions",
)


def _project_package(
    conn: Connection,
    project: str,
    actor: str,
    task_id: str,
    tool: str | None,
) -> tuple[str, dict]:
    member, role, epoch = sync_feed.scope_for(conn, project, actor)
    task = _require_working_task(conn, project, task_id)
    if not can_execute(task, member, role):
        raise not_found("Рабочий пакет")
    if task["impact"]["status"] != "unaffected":
        raise DomainError("package_context_changed", "Обновите основание рабочего плана.")
    target = resolve_tool(tool) if tool is not None else "manual"
    if target is None:
        raise DomainError(
            "package_tool_unknown", "Уточните инструмент или выберите ручную работу.", 422
        )
    contracts, _ = task_technical_basis(conn, project)
    manifest = {
        "schema_version": 1,
        "purpose": "task",
        "target": target,
        "sources": {
            **task["result_basis"],
            "task_id": task_id,
            "task_version": task["version"],
            "contract_revision_ids": sorted(contracts.get(task_id, ())),
        },
        "task": select_fields(
            task,
            (
                "title",
                "goal",
                "expected_result",
                "deadline",
                "verification_method",
            ),
        ),
        "prerequisites": task["depends_on"],
        "requirements": [
            select_fields(item, ("id", "description", "mandatory"))
            for item in task["result_requirement_basis"]
        ],
        "acceptance_criteria": task["criteria"],
        "instructions": [
            "Уточните недостающие данные и права на рабочие материалы.",
            "Выполните задачу в пределах утверждённых требований.",
            "Проверьте результат по критериям и запишите фактические результаты проверок.",
        ],
        "report_fields": list(_REPORT_FIELDS),
    }
    check_material(manifest)
    scope = sync_feed.encode_cursor(conn, "task-package-scope", [project, member, role, epoch])
    fingerprint = hashlib.sha256(encode([scope, manifest]).encode()).hexdigest()
    return fingerprint, manifest


def issue(
    conn: Connection,
    project: str,
    actor: str,
    task_id: str,
    *,
    tool: str | None = None,
) -> dict:
    fingerprint, manifest = _project_package(conn, project, actor, task_id, tool)
    return {
        "manifest": manifest,
        "basis_token": sync_feed.encode_cursor(conn, "task-package", [fingerprint]),
    }


def reopen(
    conn: Connection,
    project: str,
    actor: str,
    task_id: str,
    basis_token: str,
    *,
    tool: str | None = None,
) -> dict:
    fingerprint, manifest = _project_package(conn, project, actor, task_id, tool)
    if sync_feed.decode_cursor(conn, "task-package", basis_token) != [fingerprint]:
        raise DomainError("package_context_changed", "Основание рабочего пакета изменилось.")
    return manifest
