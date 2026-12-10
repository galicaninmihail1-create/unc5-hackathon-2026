"""Acceptance regressions for BE-007 technical provenance and integration."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from pydantic import ValidationError
from test_auth import COOKIE, browser, register
from test_execution import materialize, route
from test_planning import create_app
from test_results import move, revision, verdict
from test_technical import BASE, draft, item, publish
from test_verification import require

from backend.api.technical_models import ResourceLink
from backend.database.store import Database
from backend.services import technical_workspace
from backend.services.errors import DomainError
from backend.services.technical_state import integration_runs


def test_late_binding_is_annotation_and_cannot_revalidate_old_review(settings):
    with browser(create_app(settings)) as lead:
        register(lead, "lead")

        def edit(_, __, ___, plan):
            plan["tasks"][0]["confirmation_policy"] = "self"

        path, _, (card, _) = materialize(lead, change=edit)
        owner = card["assignee_membership_id"]
        producer = publish(lead, path, "producer", item("component", "Producer", owner_id=owner))
        consumer = publish(lead, path, "consumer", item("component", "Consumer", owner_id=owner))
        older = publish(
            lead,
            path,
            "source",
            item(
                "contract",
                "Existing contract",
                interface_type="data",
                inline_spec="Integer",
                providers=[producer["resource_id"]],
                consumers=[consumer["resource_id"]],
                owner_id=owner,
            ),
        )
        url = route(path, card)
        criterion = card["criteria"][0]["id"]
        move(lead, url, "start", 1).raise_for_status()
        result, _ = revision(lead, path, url, 2, criterion)
        move(lead, url, "submit_for_review", 3, result).raise_for_status()
        verdict(lead, result, 4, criterion).raise_for_status()
        move(lead, url, "complete", 5, result).raise_for_status()
        history = lead.get(result + "/reviews").json()
        annotation = item(
            "binding",
            "Retrospective claim",
            result_id=result.rsplit("/", 1)[-1],
            contract_revisions=[older["id"]],
        )
        receipt = require(draft(lead, path, "late", annotation), 201)
        view = lead.get(result + "/technical-context").json()
        assert view["basis_provenance"] == "historical_annotation" and not view["current"]
        assert view["contract_revisions"] == []
        assert not lead.get(f"{path}{BASE}/revisions/{receipt['id']}").json()["current"]
        assert lead.get(result + "/reviews").json() == history
        assert lead.get(result).json()["historically_confirmed"]


@pytest.mark.parametrize(
    "scope, purposes, error",
    [
        ("intermediate", [], "integration_evidence_required"),
        ("intermediate", ["vertical_slice"], "integration_evidence_required"),
        ("final", ["vertical_slice"], "integration_main_flow_required"),
        ("final", ["main_flow"], "integration_evidence_required"),
    ],
)
def test_integration_point_checks_approved_scope(settings, monkeypatch, scope, purposes, error):
    from backend.services import technical_state

    with browser(create_app(settings)) as lead:
        register(lead, "lead")

        def edit(_, __, ___, plan):
            plan["milestones"][0].update(
                requires_integration_evidence=True, integration_scope=scope
            )

        path, _, (_, child) = materialize(lead, change=edit)
        point = child["milestone_id"]
        monkeypatch.setattr(
            technical_state,
            "current_resources",
            lambda *args: [
                {
                    "id": purpose,
                    "kind": "scenario",
                    "data": {"milestone_id": point, "purpose": purpose},
                }
                for purpose in purposes
            ],
        )
        with Database(settings.database_path).transaction() as repo:
            with pytest.raises(DomainError) as caught:
                integration_runs(repo.connection, path.rsplit("/", 1)[-1], point, {})
        assert caught.value.code == error


@pytest.mark.parametrize(
    ("url", "valid"),
    [
        ("https://www.figma.com/design/example?node-id=0-1", True),
        ("https://figma.com/design/feature?node-id=2%3A4", True),
        ("https://example.test/guide#install-local", True),
        ("https://example.test/image?token=abcdef", False),
        ("https://example.test/#access_token=secret", False),
        ("https://evil.example/?node-id=0-1", False),
        ("https://user:pass@example.test/", False),
        ("file:///etc/hosts", False),
    ],
)
def test_resource_links_accept_only_portable_anchors_and_known_selectors(url, valid):
    if valid:
        assert ResourceLink(label="Public material", url=url).url.scheme == "https"
    else:
        with pytest.raises(ValidationError):
            ResourceLink(label="Public material", url=url)


def test_quota_serializes_two_competing_registrations(settings, monkeypatch):
    monkeypatch.setattr(technical_workspace, "MAX_RESOURCES", 1)
    app = create_app(settings)
    with browser(app) as lead:
        register(lead, "lead")
        project = require(lead.post("/api/v1/projects", json={"name": "Quota"}), 201)
        path = "/api/v1/projects/" + project["id"]
        owner = lead.get(path + "/members").json()[0]["id"]
        barrier = Barrier(2)
        cookie = lead.cookies[COOKIE]

        def contend(key):
            with browser(app, cookies={COOKIE: cookie}) as actor:
                barrier.wait(timeout=5)
                return draft(actor, path, key, item("component", key, owner_id=owner))

        with ThreadPoolExecutor(2) as pool:
            outcomes = list(pool.map(contend, ["first", "second"]))
        assert sorted(response.status_code for response in outcomes) == [201, 413]
        winner = next(response for response in outcomes if response.status_code == 201)
        recorded = winner.json()
        assert (
            draft(
                lead,
                path,
                "next-version",
                item("component", "New", owner_id=owner),
                resource=recorded["resource_id"],
                version=1,
            ).status_code
            == 201
        )
        entries = lead.get(f"{path}{BASE}/resources/{recorded['resource_id']}/revisions").json()
        assert [row["version"] for row in entries] == [2, 1]


def test_openapi_declares_csrf_idempotency_versions_and_attachment_errors(settings):
    with browser(create_app(settings)) as client:
        schema = require(client.get("/openapi.json"), 200)
        root = "/api/v1/projects/{project_id}"
        upload = schema["paths"][root + "/results/{revision_id}/attachments"]["post"]
        assert set(upload["requestBody"]["content"]) == {"application/octet-stream"}
        for code in ("413", "415"):
            assert upload["responses"][code]["content"]["application/json"]["schema"][
                "$ref"
            ].endswith("/ErrorResponse")
        tracked = (
            "/plan/tasks/{task_id}/transitions",
            "/results/{revision_id}/attachments",
            "/results/{revision_id}/critical-review",
            "/requirements/{requirement_id}/confirmations",
            "/plan/milestones/{milestone_id}/confirmations",
            "/technical-workspace/resources",
        )
        for path in tracked:
            parameters = {
                param["name"]: param for param in schema["paths"][root + path]["post"]["parameters"]
            }
            assert parameters["X-Hakai-CSRF"]["required"]
            assert parameters["X-Hakai-CSRF"]["schema"]["const"] == "1"
            assert parameters["Idempotency-Key"]["required"]
