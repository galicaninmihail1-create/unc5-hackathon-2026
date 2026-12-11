"""Private lazy package variants and statement import."""

from test_auth import browser, register
from test_execution import decision, materialize, route
from test_governance import command
from test_lobby import joined
from test_planning import create_app
from test_technical import approve, create_technical_context, draft
from test_verification import require


def package(client, endpoint, task, kind):
    return require(client.post(endpoint, json={"kind": kind, "task_id": task["id"]}), 200)


def test_starter_and_continuation_use_actual_results_and_import_a_statement(settings):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as other:
        register(lead, "lead")
        register(other, "other")
        path, _, (task, _) = materialize(lead)
        joined(lead, other, path, "mentor")
        endpoint = path + "/work-packages"
        url = route(path, task)
        require(decision(lead, url, "start", 1), 200)

        starter = package(lead, endpoint, task, "starter")
        assert starter["manifest"]["starter"]["focus_tasks"]
        continuation = package(lead, endpoint, task, "continuation")
        assert continuation["manifest"]["continuation"]["progress"] is None
        address = endpoint + "/" + continuation["package_id"]
        body = {
            "summary": "Implemented the first call",
            "expected_version": continuation["version"],
        }
        reported = require(command(lead, address + "/reports", "report", **body), 201)
        assert require(command(lead, address + "/reports", "report", **body), 201) == reported
        assert command(other, address + "/reports", "foreign", **body).status_code == 404
        assert lead.get(address).status_code == 409
        fresh = package(lead, endpoint, task, "continuation")
        progress = fresh["manifest"]["continuation"]["progress"]
        assert progress["basis"] == "participant_report"
        assert progress["source_id"] == reported["id"]
        assert progress["summary"] == body["summary"]
        assert require(lead.get(url), 200)["status"] == "in_progress"


def test_integration_package_invalidates_only_linked_contract_consumers(settings):
    app = create_app(settings)
    with browser(app) as lead:
        user = register(lead, "lead").json()
        path, _, (task, other) = materialize(lead)
        owner = next(
            row["id"]
            for row in require(lead.get(path + "/members"), 200)
            if row["user_id"] == user["id"]
        )
        endpoint = path + "/work-packages"
        _, _, _, contract, data, _ = create_technical_context(lead, path, owner, owner, task)
        integrated = package(lead, endpoint, task, "integration")
        plain = package(lead, endpoint, other, "task")
        projection = integrated["manifest"]["integration"][0]
        assert projection["revision_id"] == contract["id"]
        assert projection["http"]["path"] == "/value"
        data["http"]["response"] = "JSON object"
        candidate = require(
            draft(
                lead,
                path,
                "updated-contract",
                data,
                resource=contract["resource_id"],
                version=contract["version"],
            ),
            201,
        )
        latest = require(approve(lead, path, candidate, "approve-updated"), 200)
        assert lead.get(endpoint + "/" + integrated["package_id"]).status_code == 409
        assert require(lead.get(endpoint + "/" + plain["package_id"]), 200) == plain
        refreshed = package(lead, endpoint, task, "integration")
        assert refreshed["manifest"]["integration"][0]["revision_id"] == latest["id"]
