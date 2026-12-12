"""Technical resources, integration gate and historical scope."""

from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from conftest import drop_sync_schema
from test_auth import COOKIE, browser, register
from test_execution import add, materialize, resolve, route
from test_planning import approve as approve_plan
from test_planning import content, create_app, minute, save, setup, task, window
from test_results import log, move, revision, verdict, write
from test_verification import critical_plan, proof, require

BASE = "/technical-workspace"


def draft(client, path, key, data, *, resource=None, version=0):
    url = path + BASE + "/resources"
    if resource:
        url += f"/{resource}/revisions"
    return write(client, url, key, expected_version=version, reason="Technical decision", data=data)


def approve(client, path, candidate, key, **extra):
    return write(
        client,
        f"{path}{BASE}/resources/{candidate['resource_id']}/approve",
        key,
        expected_version=candidate["version"],
        revision_id=candidate["id"],
        reason="Manually reviewed",
        **extra,
    )


def publish(client, path, name, data):
    candidate = require(draft(client, path, name, data), 201)
    return require(approve(client, path, candidate, name + "-approve"), 200)


def item(kind, name, **details):
    return {"kind": kind, "name": name, "description": f"Technical scope for {name}"} | details


def api_client(client, path, resource):
    return f"{path}{BASE}/resources/{resource}"


def by_revision(client, path, revision_id):
    return require(client.get(f"{path}{BASE}/revisions/{revision_id}"), 200)


def build_plan(lead, reviewer, *, joint=False, chain=False):
    def edit(path, req, owner, plan):
        critical_plan(lead, reviewer)(path, req, owner, plan)
        root, independent = plan["tasks"]
        root.update(integration=True, milestone_id="demo")
        if joint:
            root["confirmation_policy"] = "milestone"
        independent.update(depends_on=[], milestone_id=None, confirmation_policy="self")
        if chain:
            member = root["reviewer_membership_id"]
            independent.update(
                confirmation_policy="reviewer",
                reviewer_membership_id=member,
                work_intervals=[window(0, 30)],
                estimate_minutes=30,
                deadline=minute(30),
            )
            root.update(
                depends_on=["B"],
                work_intervals=[window(30, 50)],
                estimate_minutes=20,
                deadline=minute(50),
            )
            plan["tasks"].append(
                task("C", owner, req, 50, 60, depends_on=[], confirmation_policy="self")
            )
            plan["milestones"][0]["integration_scope"] = "final"
        plan["milestones"][0]["requires_integration_evidence"] = True

    return edit


def create_technical_context(lead, path, member, owner, card):
    producer = publish(lead, path, "producer", item("component", "Producer", owner_id=owner))
    consumer = publish(lead, path, "consumer", item("component", "Consumer", owner_id=member))
    workspace = publish(
        lead,
        path,
        "workspace",
        item(
            "workspace",
            "Shared",
            integration_owner_id=member,
            components=[producer["resource_id"], consumer["resource_id"]],
            environment=[{"name": "APP_PORT", "purpose": "Local service port"}],
        ),
    )
    contract_data = item(
        "contract",
        "Exchange",
        interface_type="http",
        owner_id=owner,
        providers=[producer["resource_id"]],
        consumers=[consumer["resource_id"]],
        task_ids=[card["id"]],
        http={"method": "GET", "path": "/value", "response": "JSON integer"},
    )
    contract = publish(lead, path, "exchange", contract_data)
    artifacts = []
    for name, component in (("output", producer), ("reader", consumer)):
        data = item(
            "artifact",
            name,
            resource_type="prototype",
            version_label="1",
            component_id=component["resource_id"],
            commit_hash="a" * 40,
        )
        artifacts.append(publish(lead, path, name, data))
    return workspace, producer, consumer, contract, contract_data, artifacts


def ordinary_round_trip(lead, reviewer, path, card, output, inspect_work=None):
    url = route(path, card)
    criterion = card["criteria"][0]["id"]
    move(lead, url, "start", 1).raise_for_status()
    first = require(add(lead, url, 2, "Awaiting a sample", key="sample-block"), 200)
    second = require(add(lead, url, 3, "Awaiting an environment", key="env-block"), 200)
    causes = second["execution"]["blockers"]
    if inspect_work:
        inspect_work("two_blockers", lead, path)
    require(resolve(lead, url, first["execution"]["blockers"][0]["id"], 4), 200)
    assert lead.get(url).json()["status"] == "blocked"
    if inspect_work:
        inspect_work("one_blocker", lead, path)
    remaining = next(cause for cause in causes if cause["description"] == "Awaiting an environment")
    require(resolve(lead, url, remaining["id"], 5), 200)
    assert lead.get(url).json()["status"] == "in_progress"
    first_result, _ = revision(lead, path, url, 6, criterion, key="ordinary-one")
    require(log(lead, first_result, 7, criterion), 201)
    move(lead, url, "submit_for_review", 8, first_result).raise_for_status()
    if inspect_work:
        inspect_work("awaiting_review", lead, path)
    refusal = require(verdict(reviewer, first_result, 9, criterion, result="changes_required"), 201)
    move(
        reviewer, url, "request_changes", 10, first_result, review_id=refusal["id"]
    ).raise_for_status()
    second_result, _ = revision(lead, path, url, 11, criterion, key="ordinary-two")
    body = output.encode()
    attachment = require(
        lead.post(
            second_result + "/attachments",
            params={
                "filename": "component-check.log",
                "criterion_id": criterion,
                "expected_version": 12,
            },
            headers={"Idempotency-Key": "ordinary-bytes"},
            content=body,
        ),
        201,
    )["id"]
    move(lead, url, "submit_for_review", 13, second_result, result_version=2).raise_for_status()
    verdict(reviewer, second_result, 14, criterion, evidence=[attachment]).raise_for_status()
    move(reviewer, url, "complete", 15, second_result, result_version=2).raise_for_status()
    if inspect_work:
        inspect_work("ordinary_complete", lead, path)
    return second_result + "/attachments/" + attachment


def exercise_integration(
    lead,
    reviewer,
    *,
    observed="The consumer read value 12",
    change="contract",
    negative=False,
    chain=False,
    run_fake=None,
    observe_upgrade=None,
    inspect_work=None,
):
    register(lead, "lead")
    joint = change == "reopen" or chain
    if reviewer is None:
        path, _, req, owner, passport = setup(lead)
        if inspect_work:
            inspect_work("before_plan", lead, path)
        plan = content(owner, req)
        plan["tasks"][0].update(
            priority="critical",
            confirmation_policy="evidence",
            integration=True,
            milestone_id="demo",
            review_limitation="Solo scope confirmed",
        )
        plan["tasks"][1].update(depends_on=[], milestone_id=None, confirmation_policy="self")
        plan["milestones"][0]["requires_integration_evidence"] = True
        save(lead, path, passport, plan).raise_for_status()
        approved_plan = require(
            approve_plan(lead, path, accepted_risk_reason="Solo with actual documented checks"), 200
        )
        card, independent = lead.get(path + "/plan").json()["tasks"]
        reviewer, member = lead, owner
        self_url = route(path, independent)
        self_criterion = independent["criteria"][0]["id"]
        move(lead, self_url, "start", 1).raise_for_status()
        self_result, _ = revision(lead, path, self_url, 2, self_criterion, key="solo-self")
        move(lead, self_url, "submit_for_review", 3, self_result).raise_for_status()
        verdict(lead, self_result, 4, self_criterion).raise_for_status()
        move(lead, self_url, "complete", 5, self_result).raise_for_status()
    else:
        reviewer_user = register(reviewer, "reviewer").json()
        prepare = build_plan(lead, reviewer_user["id"], joint=joint, chain=chain)

        def edit(path, req, owner, plan):
            prepare(path, req, owner, plan)
            if inspect_work:
                inspect_work("before_plan", lead, path)
                if chain:
                    plan["tasks"][2]["phase"] = "testing"

        path, approved_plan, cards = materialize(lead, member=reviewer, change=edit)
        card, independent = cards[:2]
        owner, member = card["assignee_membership_id"], card["reviewer_membership_id"]
    if inspect_work:
        inspect_work("approved", lead, path)
        if reviewer is not lead:
            inspect_work("member", reviewer, path)
    attachment_url = None
    if chain:
        assert not lead.get(route(path, card)).json()["actions"]["start"]["allowed"]
        ordinary = independent
        independent = cards[2]
        move(lead, route(path, independent), "start", 1).raise_for_status()
        attachment_url = ordinary_round_trip(lead, reviewer, path, ordinary, observed, inspect_work)
        assert lead.get(route(path, card)).json()["actions"]["start"]["allowed"]
    _, producer, consumer, contract, contract_data, artifacts = create_technical_context(
        lead,
        path,
        member,
        owner,
        card,
    )
    demo = None
    if negative and inspect_work:
        demo = publish(
            lead,
            path,
            "demo-build",
            item(
                "artifact",
                "Sample demonstration",
                resource_type="demonstration",
                version_label="v1",
                commit_hash="d" * 40,
                component_revisions=[producer["id"], consumer["id"]],
                contract_revisions=[contract["id"]],
            ),
        )
        artifacts.append(demo)
        inspect_work("demo_registered", lead, path)
    data = item(
        "scenario",
        "Round trip",
        purpose="vertical_slice" if change == "component" else "main_flow",
        owner_id=member,
        milestone_id=card["milestone_id"],
        task_ids=[card["id"]],
        component_revisions=[producer["id"], consumer["id"]],
        contract_revisions=[contract["id"]],
        artifact_revisions=[row["id"] for row in artifacts],
        steps=["Request the integer", "Observe the consumer output"],
        success_criteria=["Consumer receives 12"],
        expected_result="Consumer receives 12",
        deadline=minute(55),
    )
    scenario = publish(lead, path, "scenario", data)
    point = path + "/plan/milestones/" + card["milestone_id"]
    assert "integration_evidence_required" in lead.get(point).json()["blockers"]
    task_url = route(path, card)
    criterion = card["criteria"][0]["id"]
    move(lead, task_url, "start", 1).raise_for_status()
    if inspect_work:
        inspect_work("critical_started", lead, path)
    result, _ = revision(lead, path, task_url, 2, criterion)
    assert move(lead, task_url, "submit_for_review", 3, result).status_code == 409
    binding = item(
        "binding",
        "Verified technical basis",
        result_id=result.rsplit("/", 1)[-1],
        contract_revisions=[contract["id"]],
        artifact_revisions=[artifacts[0]["id"]],
        component_revisions=[producer["id"], consumer["id"]],
    )
    assert require(draft(lead, path, "binding", binding), 201)["state"] == "approved"
    assert require(lead.get(result + "/technical-context"), 200)["current"]
    evidence = require(
        write(
            lead,
            result + "/evidence",
            "actual-run",
            expected_version=3,
            criterion_id=criterion,
            kind="check_log",
            text=observed,
        ),
        201,
    )["id"]
    move(lead, task_url, "submit_for_review", 4, result).raise_for_status()
    manual = {"manual_reason": "Hako disabled", "limitations": ["Local run only"]}
    if run_fake:
        manual = run_fake(lead, result, criterion, 5)
    else:
        assert lead.get(result + "/critical-review").json()["state"] == "unavailable"
    verdict(
        reviewer, result, 5, criterion, evidence=[evidence], verification_kind="documented_check"
    ).raise_for_status()
    if joint:
        signed = write(
            reviewer,
            result + "/critical-review/decisions",
            "joint-sign",
            expected_version=6,
            **manual,
        )
        require(signed, 201)
        assert lead.get(task_url).json()["status"] == "review"
    else:
        require(move(reviewer, task_url, "complete", 6, result, critical_review=manual), 200)
    material = proof(card, result, criterion, evidence)
    run_data = item(
        "run",
        "Local round trip",
        scenario_revision_id=scenario["id"],
        component_revisions=data["component_revisions"],
        contract_revisions=data["contract_revisions"],
        artifact_revisions=data["artifact_revisions"],
        build_revision_id=demo["id"] if demo else None,
        environment="Local",
        executed_at=datetime.now(UTC).isoformat(),
        method="Local HTTP and consumer",
        actions=["Ran the producer", "Read the actual consumer response"],
        expected_result="Consumer receives 12",
        observed_result=observed,
        source="human",
        proofs=[material],
    )
    if negative:
        ai = require(draft(reviewer, path, "ai-claim", run_data | {"source": "external_ai"}), 201)
        assert (
            approve(lead, path, ai, "ai-pass", outcome="passed", method="Read").status_code == 422
        )
        wrong = run_data | {"contract_revisions": []}
        assert draft(reviewer, path, "wrong-versions", wrong).status_code == 422
        failed = require(
            draft(reviewer, path, "failed", run_data | {"errors": ["Unexpected output"]}), 201
        )
        assert (
            approve(lead, path, failed, "bad-pass", outcome="passed", method="Read").status_code
            == 422
        )
        require(approve(lead, path, failed, "fail", outcome="failed", method="Read"), 200)
        assert by_revision(lead, path, failed["id"])["verification"] == "failed"
        assert lead.get(point).json()["state"] == "waiting"
    run = require(draft(reviewer, path, "run", run_data), 201)
    assert (
        require(lead.get(f"{path}{BASE}/revisions/{run['id']}"), 200)["verification"] == "pending"
    )
    if reviewer is not lead:
        assert (
            approve(
                reviewer, path, run, "unauthorized", outcome="passed", method="Read log"
            ).status_code
            == 403
        )
    require(
        approve(lead, path, run, "pass", outcome="passed", method="Observed actual output"), 200
    )
    state = require(lead.get(point), 200)
    assert "integration_evidence_required" not in state["blockers"]
    summary = require(lead.get(path + "/requirements/verification"), 200)
    req = summary["items"][0]["requirement_id"]
    check = {
        "expected_version": 0,
        "plan_id": card["plan_id"],
        "reason": "Integrated flow observed",
        "tasks": [
            {
                "task_id": card["id"],
                "task_version": 7,
                "result_id": material["result_id"],
                "result_version": 1,
            }
        ],
        "criteria": [
            {"item": state["readiness_criteria"][0], "method": "Local HTTP", "proof": material}
        ],
        "artifacts": [
            {"item": state["expected_artifacts"][0], "method": "Read evidence", "proof": material}
        ],
        "requirement_decisions": {
            req: {
                "revision_id": summary["revision_id"],
                "expected_version": 0,
                "decision": "confirmed",
                "method": "Observed the exchange",
                "reason": "Observed the expected value",
                "proofs": [material],
            }
        },
    }
    assert write(lead, point + "/confirmations", "point", **check).status_code == 409
    check["integration_run_ids"] = [run["id"]]
    if joint:
        invalid = check | {
            "artifacts": [
                check["artifacts"][0] | {"proof": material | {"evidence_ids": [str(uuid4())]}}
            ]
        }
        assert write(lead, point + "/confirmations", "rollback-point", **invalid).status_code == 422
        assert lead.get(task_url).json()["status"] == "review"
        assert lead.get(path + "/requirements/verification").json()["items"][0]["version"] == 0
    require(write(lead, point + "/confirmations", "point", **check), 201)
    assert lead.get(point).json()["state"] == "confirmed"
    if inspect_work:
        inspect_work("confirmed", lead, path)
    if negative:
        regression = require(
            draft(
                reviewer,
                path,
                "regression-run",
                run_data | {"errors": ["Consumer rejected the reply"]},
            ),
            201,
        )
        assert lead.get(point).json()["state"] == "confirmed"
        require(
            approve(lead, path, regression, "regression", outcome="failed", method="Observed"), 200
        )
        assert lead.get(point).json()["state"] == "needs_review"
        if inspect_work:
            inspect_work("negative_run", lead, path)
        assert (
            write(
                lead, point + "/confirmations", "use-old-pass", **(check | {"expected_version": 1})
            ).status_code
            == 409
        )
        repaired = require(draft(reviewer, path, "repaired-run", run_data), 201)
        require(approve(lead, path, repaired, "repaired", outcome="passed", method="Observed"), 200)
        next_req = check["requirement_decisions"][req] | {"expected_version": 1}
        require(
            write(
                lead,
                point + "/confirmations",
                "restore-point",
                **(
                    check
                    | {
                        "expected_version": 1,
                        "integration_run_ids": [repaired["id"]],
                        "requirement_decisions": {req: next_req},
                    }
                ),
            ),
            201,
        )
        assert lead.get(point).json()["state"] == "confirmed"
        if inspect_work:
            inspect_work("recovered_run", lead, path)
    candidate = None
    if change == "contract":
        candidate = require(
            draft(
                lead,
                path,
                "new-contract",
                contract_data
                | {
                    "breaking": True,
                    "compatibility_notes": "Old path removed",
                    "adaptation": "Change consumer path",
                    "http": contract_data["http"] | {"path": "/v2/value"},
                },
                resource=contract["resource_id"],
                version=1,
            ),
            201,
        )
        assert lead.get(point).json()["state"] == "confirmed"
        assert (
            lead.get(api_client(lead, path, contract["resource_id"])).json()["approved"]["id"]
            == contract["id"]
        )
        if inspect_work:
            inspect_work("candidate", lead, path)
        require(approve(lead, path, candidate, "replace-contract"), 200)
    elif change == "component":
        revised = item("component", "Producer v2", owner_id=owner)
        new_component = require(
            draft(
                lead, path, "new-component", revised, resource=producer["resource_id"], version=1
            ),
            201,
        )
        assert lead.get(point).json()["state"] == "confirmed"
        require(approve(lead, path, new_component, "approve-component"), 200)
    else:
        require(move(lead, task_url, "reopen", 8 if joint else 7, result, reason="Regression"), 200)
    assert lead.get(point).json()["state"] == "needs_review"
    assert (
        lead.get(path + "/requirements/verification").json()["items"][0]["state"] == "needs_review"
    )
    assert by_revision(lead, path, run["id"])["verification"] == "needs_review"
    if inspect_work:
        inspect_work("stale", lead, path)
    if change != "reopen":
        assert not lead.get(result + "/technical-context").json()["current"]
    unaffected = lead.get(route(path, independent)).json()
    if chain:
        assert unaffected["status"] == "in_progress" and unaffected["version"] == 2
    elif independent["confirmation_policy"] != "self" or unaffected["status"] != "done":
        assert unaffected["actions"]["start"]["allowed"]
    if candidate:
        affected = require(lead.get(f"{path}{BASE}/revisions/{candidate['id']}/impact"), 200)
        assert affected["task_ids"] == [card["id"]]
        assert scenario["resource_id"] in affected["scenario_ids"]
    assert lead.get(path + "/plan").json()["approved"] == approved_plan
    if chain:
        current = lead.get(task_url).json()["version"]
        move(
            lead, task_url, "reopen", current, result, reason="Contract changed"
        ).raise_for_status()
        if inspect_work:
            inspect_work("reopened", lead, path)
        next_result, version = revision(lead, path, task_url, current + 1, criterion, key="redo")
        require(
            draft(
                lead,
                path,
                "rebind",
                binding
                | {
                    "result_id": next_result.rsplit("/", 1)[-1],
                    "contract_revisions": [candidate["id"]],
                },
            ),
            201,
        )
        after = observe_upgrade() if observe_upgrade else observed
        inspected = require(
            write(
                lead,
                next_result + "/evidence",
                "updated-observation",
                expected_version=version,
                criterion_id=criterion,
                kind="check_log",
                text=after,
            ),
            201,
        )["id"]
        move(
            lead, task_url, "submit_for_review", version + 1, next_result, result_version=2
        ).raise_for_status()
        assessment = run_fake(lead, next_result, criterion, version + 2) if run_fake else manual
        verdict(
            reviewer,
            next_result,
            version + 2,
            criterion,
            evidence=[inspected],
            verification_kind="documented_check",
        ).raise_for_status()
        require(
            write(
                reviewer,
                next_result + "/critical-review/decisions",
                "renewed-review",
                expected_version=version + 3,
                **assessment,
            ),
            201,
        )
        new_scenario = require(
            draft(
                lead,
                path,
                "updated-scenario",
                data | {"contract_revisions": [candidate["id"]]},
                resource=scenario["resource_id"],
                version=1,
            ),
            201,
        )
        require(approve(lead, path, new_scenario, "accept-updated-scenario"), 200)
        new_proof = proof(card, next_result, criterion, inspected) | {"result_version": 2}
        renewed = require(
            draft(
                reviewer,
                path,
                "updated-run",
                run_data
                | {
                    "scenario_revision_id": new_scenario["id"],
                    "contract_revisions": [candidate["id"]],
                    "observed_result": after,
                    "proofs": [new_proof],
                },
            ),
            201,
        )
        require(
            approve(
                lead,
                path,
                renewed,
                "confirm-updated-run",
                outcome="passed",
                method="Observed new interface",
            ),
            200,
        )
        require(
            write(
                lead,
                point + "/confirmations",
                "confirm-updated-point",
                **(
                    check
                    | {
                        "expected_version": 1,
                        "integration_run_ids": [renewed["id"]],
                        "tasks": [
                            {
                                "task_id": card["id"],
                                "task_version": version + 4,
                                "result_id": new_proof["result_id"],
                                "result_version": 2,
                            }
                        ],
                        "criteria": [check["criteria"][0] | {"proof": new_proof}],
                        "artifacts": [check["artifacts"][0] | {"proof": new_proof}],
                        "requirement_decisions": {
                            req: check["requirement_decisions"][req]
                            | {
                                "expected_version": 1,
                                "proofs": [new_proof],
                            }
                        },
                    }
                ),
            ),
            201,
        )
        assert lead.get(point).json()["state"] == "confirmed"
        if inspect_work:
            inspect_work("restored", lead, path)
        return path, point, contract, run, attachment_url
    return path, point, contract, run


@pytest.mark.parametrize("change", ["contract", "component", "reopen"])
def test_integration_workflow_and_restart(settings, change):
    settings = replace(settings, ai_disabled=True)
    with browser(create_app(settings)) as lead, browser(create_app(settings)) as reviewer:
        path, point, contract, run = exercise_integration(
            lead, reviewer, change=change, negative=change == "contract"
        )
        cookie = lead.cookies[COOKIE]
    with browser(create_app(settings), cookies={COOKIE: cookie}) as lead:
        assert not lead.get(point + "/confirmations").json()[0]["current"]
        assert by_revision(lead, path, contract["id"])["state"] == (
            "superseded" if change == "contract" else "approved"
        )
        assert by_revision(lead, path, run["id"])["decision"]["outcome"] == "passed"


def test_workspace_solo_non_code_ownership_versions_and_scoped_links(settings):
    with browser(create_app(settings)) as lead, browser(create_app(settings)) as other:
        register(lead, "lead")
        register(other, "other")
        path = lead.post("/api/v1/projects", json={"name": "Design"}).json()["id"]
        path = "/api/v1/projects/" + path
        foreign = other.post("/api/v1/projects", json={"name": "Other"}).json()["id"]
        owner = lead.get(path + "/members").json()[0]["id"]
        bad = item(
            "workspace",
            "Unsafe",
            integration_owner_id=owner,
            environment=[{"name": "API_KEY", "purpose": "value", "value": "raw"}],
        )
        assert draft(lead, path, "unsafe", bad).status_code == 422
        design = publish(lead, path, "design", item("component", "Prototype", owner_id=owner))
        workspace = publish(
            lead,
            path,
            "workspace",
            item(
                "workspace",
                "Design context",
                integration_owner_id=owner,
                components=[design["resource_id"]],
                stack=["Paper prototype"],
            ),
        )
        expected = item("workspace", "Second edition", integration_owner_id=owner)
        new = require(draft(lead, path, "second", expected, version=1), 201)
        assert draft(lead, path, "second", expected, version=1).json() == new
        assert draft(lead, path, "wrong-version", expected, version=1).status_code == 409
        state = lead.get(path + BASE).json()
        assert (
            state["workspace"]["id"] == workspace["id"]
            and state["candidate"]["revision_id"] == new["id"]
        )
        assert other.get(f"{path}{BASE}/revisions/{workspace['id']}").status_code == 404
        assert (
            other.get(f"/api/v1/projects/{foreign}{BASE}/revisions/{workspace['id']}").status_code
            == 404
        )
        assert (
            draft(
                lead,
                path,
                "foreign-component",
                expected | {"components": [str(uuid4())]},
                version=2,
            ).status_code
            == 422
        )
        assert (
            draft(
                lead,
                path,
                "link",
                item(
                    "artifact",
                    "Unsafe link",
                    resource_type="design",
                    version_label="1",
                    reference={"label": "Link", "url": "file:///etc/passwd"},
                ),
            ).status_code
            == 422
        )


def test_component_authority_contract_review_race_and_payload_limit(settings):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from test_lobby import joined

    from backend.services.technical_workspace import MAX_BYTES

    app = create_app(settings)
    with (
        browser(app) as lead,
        browser(app) as member,
        browser(app) as mentor,
    ):
        register(lead, "lead")
        register(member, "member")
        register(mentor, "mentor")
        path = (
            "/api/v1/projects/"
            + lead.post(
                "/api/v1/projects",
                json={"name": "Interface owners"},
            ).json()["id"]
        )
        owner = lead.get(path + "/members").json()[0]["id"]
        participant = joined(lead, member, path)["id"]
        joined(lead, mentor, path, "mentor")
        producer = publish(lead, path, "producer", item("component", "Data", owner_id=owner))
        consumer = publish(
            lead, path, "consumer", item("component", "Design", owner_id=participant)
        )
        revised = item("component", "Design v2", owner_id=participant)
        candidate = require(
            draft(
                member, path, "member-change", revised, resource=consumer["resource_id"], version=1
            ),
            201,
        )
        assert approve(member, path, candidate, "unauthorized").status_code == 403
        assert (
            draft(
                member,
                path,
                "replace-owner",
                revised | {"owner_id": owner},
                resource=consumer["resource_id"],
                version=2,
            ).status_code
            == 403
        )
        require(approve(lead, path, candidate, "accepted"), 200)
        assert mentor.get(path + BASE).status_code == 403
        assert mentor.get(f"{path}{BASE}/revisions/{candidate['id']}").status_code == 403
        assert (
            mentor.get(f"{path}{BASE}/resources/{consumer['resource_id']}/revisions").status_code
            == 403
        )
        source = item(
            "contract",
            "Design handoff",
            interface_type="design",
            providers=[producer["resource_id"]],
            consumers=[consumer["resource_id"]],
            owner_id=owner,
            reference={"label": "Design", "url": "https://example.test/interface"},
        )
        interface = require(draft(lead, path, "interface", source), 201)
        barrier = Barrier(2)
        cookie = lead.cookies[COOKIE]

        def contend(key):
            with browser(app, cookies={COOKIE: cookie}) as actor:
                barrier.wait(timeout=5)
                return approve(actor, path, interface, key)

        with ThreadPoolExecutor(2) as pool:
            outcomes = list(pool.map(contend, ["approve-one", "approve-two"]))
        assert sorted(response.status_code for response in outcomes) == [200, 409]
        winner = next(response for response in outcomes if response.status_code == 200)
        winner_key = "approve-one" if winner is outcomes[0] else "approve-two"
        assert approve(lead, path, interface, winner_key).json() == winner.json()
        assert by_revision(lead, path, interface["id"])["fingerprint"] is None
        assert member.post(path + "/leave").status_code == 204
        assert member.get(path + BASE).status_code == 404
        assert (
            draft(
                member, path, "member-change", revised, resource=consumer["resource_id"], version=1
            ).status_code
            == 404
        )
        assert by_revision(lead, path, candidate["id"])["owner_needs_assignment"]
        assert by_revision(lead, path, consumer["id"])["state"] == "superseded"
        oversized = lead.post(
            path + BASE + "/resources",
            content=iter([b" " * MAX_BYTES, b"x"]),
            headers={"Idempotency-Key": "over-limit", "Content-Type": "application/json"},
        )
        assert oversized.status_code == 413


def test_integration_classification_cannot_use_an_ordinary_point(settings):
    from test_planning import approve as approve_plan
    from test_planning import content, save, setup

    with browser(create_app(settings)) as lead:
        register(lead, "lead")
        path, _, req, owner, passport = setup(lead)
        plan = content(owner, req)
        plan["tasks"][0].update(integration=True, priority="medium", milestone_id="demo")
        plan["milestones"][0]["requires_integration_evidence"] = True
        invalid = require(save(lead, path, passport, plan), 200)
        assert "critical_integration_task_required" in {
            item["code"] for item in invalid["validation"]["errors"]
        }
        assert approve_plan(lead, path).status_code == 409
        plan["tasks"][0]["integration"] = False
        plan["milestones"][0]["requires_integration_evidence"] = False
        require(save(lead, path, passport, plan, 1), 200)
        approve_plan(lead, path, 2).raise_for_status()
        card, child = lead.get(path + "/plan").json()["tasks"]
        _, p, c, contract, _, materials = create_technical_context(
            lead,
            path,
            owner,
            owner,
            card,
        )
        scenario = item(
            "scenario",
            "Ordinary point",
            purpose="vertical_slice",
            owner_id=owner,
            milestone_id=child["milestone_id"],
            task_ids=[card["id"]],
            component_revisions=[p["id"], c["id"]],
            contract_revisions=[contract["id"]],
            artifact_revisions=[row["id"] for row in materials],
            steps=["Check the flow"],
            success_criteria=["Output observable"],
            expected_result="Output",
            deadline=minute(55),
        )
        denied = require(draft(lead, path, "wrong-point", scenario), 422)
        assert denied["error"]["code"] == "integration_point_required"


def test_v13_migration_rollback_preserves_user_version_and_foreign_keys(settings, monkeypatch):
    import sqlite3

    from backend.database import store
    from backend.database.store import Database

    db = Database(settings.database_path)
    db.initialize()
    with db.transaction(write=True) as repo:
        drop_sync_schema(repo.connection)
        for table in ("technical_requests", "technical_revisions"):
            repo.connection.execute(f"DROP TABLE {table}")
        repo.connection.execute("PRAGMA user_version=12")
    with monkeypatch.context() as patch:
        patch.setattr(store, "TECHNICAL_SCHEMA", (*store.TECHNICAL_SCHEMA, "INVALID DDL"))
        with pytest.raises(sqlite3.OperationalError):
            db.initialize()
    with db.transaction() as repo:
        assert repo.connection.execute("PRAGMA user_version").fetchone() == (12,)
        assert not repo.connection.execute(
            "SELECT name FROM sqlite_master WHERE name='technical_revisions'"
        ).fetchone()
    db.initialize()
    db.initialize()
    with db.transaction() as repo:
        assert repo.connection.execute("PRAGMA user_version").fetchone() == (29,)
        assert repo.connection.execute("PRAGMA foreign_key_check").fetchall() == []
        assert not repo.connection.execute("SELECT id FROM technical_revisions").fetchall()


def test_write_authorization_is_rechecked_after_http_dependencies(settings, monkeypatch):
    from test_lobby import joined

    from backend.database.store import Database
    from backend.services.technical_workspace import TechnicalService

    app = create_app(settings)
    with browser(app) as lead, browser(app) as member:
        register(lead, "lead")
        register(member, "member")
        path = (
            "/api/v1/projects/"
            + lead.post(
                "/api/v1/projects",
                json={"name": "Revoked owner"},
            ).json()["id"]
        )
        participant = joined(lead, member, path)["id"]
        data = item("component", "Scope", owner_id=participant)
        card = publish(lead, path, "scope", data)
        original = TechnicalService.mutate

        def revoke(service, *args, **kwargs):
            with Database(settings.database_path).transaction(write=True) as repo:
                repo.connection.execute(
                    "UPDATE project_memberships SET state='removed' WHERE id=?",
                    (participant,),
                )
            return original(service, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(TechnicalService, "mutate", revoke)
            denied = draft(
                member,
                path,
                "revoked",
                data | {"name": "Edited"},
                resource=card["resource_id"],
                version=1,
            )
        assert denied.status_code == 404
        assert lead.get(api_client(lead, path, card["resource_id"])).json()["candidate"] is None


def test_run_freshness_is_local_and_tracks_scenario_dependencies():
    from backend.services.technical_state import run_basis_current

    first = {"id": "first", "kind": "scenario", "data": {"contract_revisions": ["contract-v1"]}}
    second = {"id": "independent", "kind": "scenario", "data": {"component_revisions": ["other"]}}
    third = {
        "id": "dependent",
        "kind": "scenario",
        "data": {"dependency_scenario_revisions": ["first"]},
    }

    def run(name, scenario, task):
        return {
            "id": name,
            "kind": "run",
            "approved_at": "2026-12-10T12:00:00Z",
            "approval_input": {"outcome": "passed"},
            "data": {
                "scenario_revision_id": scenario,
                "build_revision_id": None,
                "proofs": [{"task_id": task, "result_id": task + "-revision", "result_version": 1}],
            },
        }

    one = run("run-first", "first", "a")
    two = run("run-independent", "independent", "b")
    three = run("run-dependent", "dependent", "c")
    objects = {
        obj["id"]: obj
        for obj in (
            first,
            second,
            third,
            one,
            two,
            three,
            {"id": "contract-v1", "kind": "contract", "data": {}},
            {"id": "other", "kind": "component", "data": {}},
        )
    }
    tasks = {
        task: {"result": {"id": task + "-revision", "version": 1, "confirmation_current": True}}
        for task in ("a", "b", "c")
    }
    assert all(run_basis_current(run, objects, tasks) for run in (one, two, three))
    revised = objects.copy()
    revised.pop("contract-v1")
    assert not run_basis_current(one, revised, tasks)
    assert not run_basis_current(three, revised, tasks)
    assert run_basis_current(two, revised, tasks)
