"""Technical basis lookup shared by task projection, integration and point verification."""

import json
from sqlite3 import Connection

from backend.services.errors import DomainError, not_found

VERSION_LINKS = {
    "component_revisions": "component",
    "artifact_revisions": "artifact",
    "contract_revisions": "contract",
    "dependency_revisions": "contract",
    "dependency_scenario_revisions": "scenario",
}


def rows(conn: Connection, clause: str, values: tuple) -> list[dict]:
    cursor = conn.execute("SELECT * FROM technical_revisions " + clause, values)
    names = [column[0] for column in cursor.description]
    output = []
    for row in cursor:
        item = dict(zip(names, row, strict=True))
        item["data"] = json.loads(item["data"])
        if item["approval_input"]:
            item["approval_input"] = json.loads(item["approval_input"])
        output.append(item)
    return output


def revision(conn: Connection, project: str, id_: str, kind: str | None = None) -> dict:
    match = rows(
        conn, "WHERE project_id=? AND id=? AND (? IS NULL OR kind=?)", (project, id_, kind, kind)
    )
    if not match:
        raise not_found("Техническая редакция")
    return match[0]


def current_resources(conn: Connection, project: str) -> list[dict]:
    return rows(conn, "WHERE project_id=? AND state='approved' ORDER BY rowid", (project,))


def annotation_results(conn: Connection, project: str) -> set[str]:
    return {
        result
        for (result,) in conn.execute(
            """SELECT r.id FROM technical_revisions b JOIN task_result_revisions r
               ON r.project_id=b.project_id AND r.id=json_extract(b.data,'$.result_id')
               WHERE b.project_id=? AND b.kind='binding'
               AND r.submitted_at IS NOT NULL AND b.created_at >= r.submitted_at""",
            (project,),
        )
    }


def task_technical_basis(conn: Connection, project: str) -> tuple[dict, dict]:
    approved = current_resources(conn, project)
    by_id = {item["id"]: item for item in approved}
    contracts = {}
    bindings = {}
    annotated = annotation_results(conn, project)
    for item in approved:
        if item["kind"] == "contract":
            for task in item["data"]["task_ids"]:
                contracts.setdefault(task, set()).add(item["id"])
        elif item["kind"] == "binding" and item["data"]["result_id"] not in annotated:
            bindings[item["data"]["result_id"]] = (
                item["data"],
                version_links_current(item["data"], by_id),
            )
    if conn.execute("PRAGMA user_version").fetchone()[0] >= 37:
        from backend.services.replanning import latest

        _, route = latest(conn, project)
        for task, required in route.get("contracts", {}).items():
            contracts.setdefault(task, set()).update(required)
    return contracts, bindings


def version_links_current(data: dict, by_id: dict) -> bool:
    pending = [id_ for field in VERSION_LINKS for id_ in data.get(field, [])]
    visited = set()
    while pending:
        id_ = pending.pop()
        if id_ in visited:
            continue
        visited.add(id_)
        item = by_id.get(id_)
        if item is None:
            return False
        pending.extend(linked for field in VERSION_LINKS for linked in item["data"].get(field, []))
    return True


def run_basis_current(
    run: dict,
    by_id: dict,
    tasks: dict,
    memo: dict[str, bool] | None = None,
) -> bool:
    checked = {} if memo is None else memo

    def assess(candidate: dict) -> bool:
        identifier = candidate["id"]
        if identifier in checked:
            return checked[identifier]
        checked[identifier] = False
        data = candidate["data"]
        scenario = by_id.get(data["scenario_revision_id"])
        if not scenario:
            return False
        if not version_links_current(data, by_id) or not version_links_current(
            scenario["data"], by_id
        ):
            return False
        if data["build_revision_id"] and data["build_revision_id"] not in by_id:
            return False
        for dependency in scenario["data"].get("dependency_scenario_revisions", []):
            previous = latest_run(by_id, dependency)
            if (
                not previous
                or previous["approval_input"]["outcome"] != "passed"
                or not assess(previous)
            ):
                return False
        for proof in data["proofs"]:
            card = tasks.get(proof["task_id"])
            outcome = card and card.get("result")
            if not outcome or outcome["id"] != proof["result_id"]:
                return False
            if outcome["version"] != proof["result_version"] or not (
                outcome["confirmation_current"] or card.get("joint_milestone_ready")
            ):
                return False
        checked[identifier] = True
        return True

    return assess(run)


def latest_run(by_id: dict, scenario: str) -> dict | None:
    return max(
        (
            item
            for item in by_id.values()
            if item["kind"] == "run" and item["data"]["scenario_revision_id"] == scenario
        ),
        key=lambda item: (item["approved_at"], item["id"]),
        default=None,
    )


def integration_runs(conn: Connection, project: str, point: str, tasks: dict) -> list[str]:
    approved = current_resources(conn, project)
    by_id = {item["id"]: item for item in approved}
    scenarios = [
        item
        for item in approved
        if item["kind"] == "scenario" and item["data"]["milestone_id"] == point
    ]
    if not scenarios:
        raise DomainError("integration_evidence_required", "Нужны утверждённые сценарии точки.")
    scope = conn.execute(
        """SELECT json_extract(data,'$.integration_scope') FROM plan_milestones
           WHERE project_id=? AND id=?""",
        (project, point),
    ).fetchone()
    if (
        scope
        and scope[0] == "final"
        and not any(item["data"]["purpose"] == "main_flow" for item in scenarios)
    ):
        raise DomainError(
            "integration_main_flow_required", "Итоговая точка требует основной сценарий."
        )
    result = []
    memo = {}
    for scenario in scenarios:
        run = latest_run(by_id, scenario["id"])
        if (
            not run
            or run["approval_input"]["outcome"] != "passed"
            or not run_basis_current(run, by_id, tasks, memo)
        ):
            raise DomainError(
                "integration_evidence_required", "Нужно актуальное выполнение сценария."
            )
        result.append(run["id"])
    return sorted(result)
