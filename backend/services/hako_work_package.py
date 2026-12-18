"""Read-only, version-bound task instructions and report contract for BE-009.4."""

import hashlib
import json
from sqlite3 import Connection
from time import time

from backend.ai.hako_context import check_material, select_fields
from backend.ai.hako_tools import resolve_tool
from backend.database.defense import project_completed
from backend.database.store import encode
from backend.services import governance_policy, hako_tool_profile, package_handoffs, sync_feed
from backend.services.errors import DomainError, not_found
from backend.services.planning import _require_working_task, _working_tasks
from backend.services.task_execution import can_execute
from backend.services.task_results import revision_for
from backend.services.technical_state import (
    current_resources,
    task_technical_basis,
    version_links_current,
)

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
    kind: str,
    handoff: dict | None = None,
    legacy: bool = False,
    *,
    adaptive: bool = True,
) -> tuple[str, dict]:
    member, role, epoch = sync_feed.scope_for(conn, project, actor)
    task = _require_working_task(conn, project, task_id)
    if project_completed(conn, project):
        raise DomainError("package_context_changed", "Рабочий проект завершён.")
    route = None
    if handoff:
        if kind != "integration" or handoff["to_member_id"] != member:
            raise not_found("Рабочий пакет")
        route = package_handoffs.Offers(conn, project).handoff(member, task_id, handoff)
    elif not can_execute(task, member, role) or (
        member not in package_handoffs.assigned(task)
        and governance_policy.read(conn, project, int(time())).mode not in {"teamlead", "solo"}
    ):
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
        "purpose": kind,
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
    declared = next(
        (row for row in hako_tool_profile.declarations(conn, member, epoch) if row["id"] == target),
        None,
    )
    if declared is not None:
        if declared["availability"] in {"unavailable", "exhausted"}:
            raise DomainError(
                "package_tool_unavailable", "Выберите ручной режим или доступный инструмент."
            )
        manifest["tool_declaration"] = select_fields(
            declared, ("id", "access", "availability", "version")
        )
    if kind == "starter":
        name = conn.execute(
            "SELECT json_extract(data,'$.name') FROM projects WHERE id=?", (project,)
        ).fetchone()[0]
        manifest["starter"] = {
            "project_name": name,
            "focus_tasks": [
                select_fields(item, ("id", "title", "expected_result", "version"))
                for item in _working_tasks(conn, project)
                if member == item["assignee_membership_id"]
                or member in item["additional_assignee_membership_ids"]
            ],
            "setup_requests": [
                "Уточните у команды доступ к рабочим материалам.",
                "Сверьте среду, версии контрактов и критерии до начала.",
            ],
        }
    elif kind == "continuation":
        manifest["continuation"] = _continuation(conn, project, task, member)
    elif kind == "integration" and legacy:
        approved = {item["id"]: item for item in current_resources(conn, project)}
        linked = [
            approved[id_] for id_ in manifest["sources"]["contract_revision_ids"] if id_ in approved
        ]
        if len(linked) != len(manifest["sources"]["contract_revision_ids"]):
            raise DomainError("package_context_changed", "Проверьте редакцию контракта.")
        if not linked or not all(version_links_current(item["data"], approved) for item in linked):
            raise DomainError(
                "package_source_missing", "Нужны актуальные утверждённые контракты задачи."
            )
        manifest["integration"] = [
            {"revision_id": item["id"], "version": item["version"]}
            | select_fields(
                item["data"],
                (
                    "title",
                    "interface_type",
                    "providers",
                    "consumers",
                    "http",
                    "inline_spec",
                    "inputs",
                    "outputs",
                    "validation_rules",
                    "error_handling",
                    "compatibility_notes",
                    "adaptation",
                    "dependency_revisions",
                ),
            )
            for item in linked
        ]
    if not legacy:
        manifest["schema_version"] = 2
        manifest["recipient_id"] = member
        manifest["sender_id"] = route["from_member_id"] if route else member
        if route:
            manifest["handoff"] = route
            manifest["sources"].update(
                from_task_id=route["source_task"]["id"],
                from_task_version=route["source_task"]["version"],
                from_result_id=route["proof"]["result_id"],
                from_result_version=route["proof"]["version"],
            )
        manifest["task"].update(
            select_fields(
                task,
                (
                    "direction",
                    "priority",
                    "assignee_membership_id",
                    "additional_assignee_membership_ids",
                ),
            )
        )
        if task["depends_on"]:
            manifest["dependency_status"] = [
                {"id": tid, "result_reference": res} for tid, res in task["result_parent_versions"]
            ]
        package_handoffs.technical_context(
            conn,
            project,
            task,
            manifest,
            {item["id"]: item for item in current_resources(conn, project)},
            handoff=route,
        )
        package_handoffs.project_context(conn, project, task, manifest)
        if adaptive:
            from backend.services import hako_adaptation

            assistance = hako_adaptation.competence(
                conn, project, member, role, task_id, epoch=epoch
            )["assistance"]
            # Bind the actual instructions, never an assessment, private history or a score.
            guidance = {
                "explain": "Поясните ключевые понятия. Начните с примера и проверьте каждый шаг.",
                "practice": "Покажите практический шаг, ожидаемый результат и способ проверки.",
                "hint": "Кратко укажите следующий шаг и контрольный признак результата.",
            }.get(assistance["depth"])
            if guidance:
                manifest["instructions"].append(guidance)
    check_material(manifest)
    scope = sync_feed.encode_cursor(conn, "task-package-scope", [project, member, role, epoch])
    fingerprint = hashlib.sha256(encode([scope, manifest]).encode()).hexdigest()
    return fingerprint, manifest


def _continuation(conn, project, task, member):
    current = task["current_result"]
    blockers = [
        select_fields(item, ("id", "kind", "description")) for item in task["execution"]["blockers"]
    ]
    if current is None or current["author_membership_id"] != member:
        return {
            "work_state": task["status"],
            "blockers": blockers,
            "progress": None,
            "request": "Укажите выполненное, оставшиеся шаги и воспроизводимые проверки.",
        }
    own = revision_for(conn, project, current["id"])
    report = json.loads(own["report"])
    confirmed = bool(task.get("result") and task["result"]["confirmation_current"])
    return {
        "work_state": task["status"],
        "blockers": blockers,
        "progress": {
            "source_id": own["id"],
            "version": own["version"],
            "basis": "human_confirmed" if confirmed else "participant_report",
            **select_fields(
                report,
                (
                    "summary",
                    "checks",
                    "issues",
                    "limitations",
                    "impact_notes",
                    "changed_artifacts",
                    "goal",
                    "decisions",
                    "compatibility",
                    "branch_or_revision",
                    "next_actions",
                ),
            ),
        },
        **(
            {"request": "Уточните оставшиеся шаги и ошибки по фактическим проверкам."}
            if not report.get("next_actions") and not confirmed
            else {}
        ),
    }


def issue(
    conn: Connection,
    project: str,
    actor: str,
    task_id: str,
    *,
    tool: str | None = None,
    kind: str = "task",
    handoff: dict | None = None,
    adaptive: bool = True,
) -> dict:
    fingerprint, manifest = _project_package(
        conn, project, actor, task_id, tool, kind, handoff, adaptive=adaptive
    )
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
    kind: str = "task",
    handoff: dict | None = None,
) -> dict:
    fingerprint, manifest = _project_package(conn, project, actor, task_id, tool, kind, handoff)
    expected = sync_feed.decode_cursor(conn, "task-package", basis_token)
    if expected != [fingerprint] and not handoff:
        # Temporary receipts issued by the preceding server may only reopen the old projection.
        fingerprint, manifest = _project_package(
            conn, project, actor, task_id, tool, kind, legacy=True
        )
    if expected != [fingerprint]:
        raise DomainError("package_context_changed", "Основание рабочего пакета изменилось.")
    return manifest
