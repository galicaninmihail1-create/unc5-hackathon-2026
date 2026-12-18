"""R-06/F-05. No network. A grant identifies one actual job and its exact contributors."""

import json
import sqlite3
from contextlib import ExitStack
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from test_auth import browser, register
from test_conversations import messages, send, spaces
from test_discussion_dialogue import answer, group_for, group_message
from test_execution import materialize
from test_external_processing import authorize_case, authorize_project, set_choice
from test_governance import command, offer
from test_group_lineage import arrange, share
from test_group_lineage import request as group_summary
from test_hako import enabled, first_job
from test_hako_dialogue import request, setup_dialogue
from test_hako_dispatch import usage_rows
from test_launch import initialize, preliminary, select, start_launch
from test_lobby import joined
from test_memberships import create
from test_planning import enabled as planning_enabled
from test_planning import setup
from test_verification import critical_plan, prepare, require, write

from backend.database import external_processing as schema
from backend.database import store
from backend.services import external_processing as processing


def permit(lead, path, operation="conversation", *, version=0, allowed=True):
    kind = "external_dialogue_transfer" if operation == "conversation" else "external_transfer"
    data = {
        "operation": operation,
        "expected_version": version,
        "policy_version": 1,
        "allow": allowed,
        "materials_permitted": allowed,
        "reason": "Confirmed rights for the indicated synthetic operation",
    }
    decision = offer(lead, path + "/governance", f"project-{operation}-{version}", kind, data)
    assert decision["status"] == "accepted"
    url = path + "/external-processing/operations/project?operation=" + operation
    current = require(lead.get(url), 200)
    assert current["status"] == ("allowed" if allowed else "refused")
    assert current["processing_enabled"] is False
    return current


def own_consent(client, path, operation="conversation", *, version=0, allow=True):
    url = path + "/external-processing/operations/consent?operation=" + operation
    info = require(client.get(url), 200)
    assert "GigaChat" in info["information"] and not info["processing_enabled"]
    return set_choice(client, url, f"purpose-{operation}-{version}", version=version, allow=allow)


def choices(path, job):
    return path + "/external-processing/projections/" + job["id"]


def grant(client, path, job, *, minutes=30, key="approved", expected=0):
    url = choices(path, job)
    response = client.get(url)
    view = require(response, 200)
    assert "no-store" in response.headers["cache-control"]
    assert view["projection_version"] and view["version"] == expected
    expires = (datetime.now(UTC) + timedelta(minutes=minutes)).isoformat()
    params = dict(
        expected_version=expected,
        policy_version=1,
        allow=True,
        expires_at=expires,
        projection_version=view["projection_version"],
    )
    accepted = require(command(client, url, key, **params), 200)
    assert accepted["status"] == "allowed" and accepted["expires_at"]
    assert accepted == require(command(client, url, key, **params), 200)
    return accepted


def proof(jobs, context):
    with jobs.database.transaction() as repo:
        return processing.evidence(repo.connection, context)


def admit(jobs, claimed, context, *, repair=False, hook=None):
    call = jobs.reserve(*claimed, repair, prepared=context)
    assert call
    authorized = jobs.authorize_dispatch(
        *claimed,
        call,
        context,
        repair=repair,
        external_admission=hook or (lambda conn, data: processing.evidence(conn, data) is not None),
    )
    return call, authorized


def structured(lead, reviewer, operation, *, member=None):
    if operation == "result_review":
        verifier = register(reviewer, "reviewer").json()["id"]
        path, _, (task, _) = materialize(
            lead, member=reviewer, change=critical_plan(lead, verifier)
        )
        _, result, _, _ = prepare(lead, path, task)
        response = write(lead, result + "/critical-review", "launch", expected_version=5)
    else:
        if operation == "plan_generation":
            path, case, *_ = setup(lead, member=member)
            endpoint = "/plan/generate"
        else:
            path, case, req, members = initialize(lead, member=member)
            if operation != "role_suggestion":
                preliminary(lead, path, req, members)
            if operation == "role_refinement":
                select(lead, path, req)
            endpoint = {
                "role_suggestion": "/working-roles/generate",
                "concept_generation": "/concepts/generate",
                "role_refinement": "/working-roles/refine",
            }[operation]
        response = start_launch(lead, path, case, endpoint)
    return path, require(response, 202)


@pytest.mark.parametrize(
    "operation",
    [
        "role_suggestion",
        "concept_generation",
        "role_refinement",
        "plan_generation",
        "result_review",
    ],
)
def test_authorized_ordinary_operation_is_exact_minimal_and_not_a_case_grant(settings, operation):
    app, _ = planning_enabled(settings)
    jobs = app.state.hako_jobs
    with browser(app) as lead, browser(app) as reviewer:
        register(lead, "lead")
        path, job = structured(lead, reviewer, operation)
        assert authorize_project(lead, path)["status"] == "accepted"
        own_consent(lead, path, operation)
        assert require(lead.get(choices(path, job)), 200)["status"] == "missing"
        permit(lead, path, operation)
        choice = grant(lead, path, job)
        assert choice["operation"] == operation and choice["job_id"] == job["id"]
        claimed = jobs.claim()
        assert claimed[0] == job["id"]
        original = jobs.context(*claimed)
        assert proof(jobs, original) is None
        context = jobs.context(*claimed, external=True)
        assert "PRIVATE" not in context.text and "LEAD ONLY" not in context.text
        assert "private_constraints" not in context.text and "learning_goals" not in context.text
        data = json.loads(context.text)["untrusted_project"]
        if operation == "concept_generation":
            assert not any(data["participants"].values())
        if operation == "plan_generation":
            assert all(set(person) <= {"availability"} for person in data["participants"].values())
        if operation == "result_review":
            assert data["materials"] and "original" not in data
        signed = proof(jobs, context)
        assert signed and signed.operation == operation and signed.provider == "gigachat"
        assert signed.consent_refs and signed.valid_until and signed.audience_digest
        for changes in (
            dict(text=context.text + " "),
            dict(token="wrong"),
            dict(actor_id="foreign"),
            dict(job_id="missing"),
            dict(operation="case_analysis"),
        ):
            assert proof(jobs, replace(context, **changes)) is None
        call, sent = admit(jobs, claimed, context)
        assert sent and not jobs.authorize_dispatch(*claimed, call, context, repair=False)
        jobs.usage(call, None, "received")
        assert usage_rows(jobs) == [("generate", "received", None, 1)]


def test_each_participant_controls_own_selected_fields_and_cannot_sign_for_another(settings):
    app, _ = planning_enabled(settings)
    jobs = app.state.hako_jobs
    with browser(app) as lead, browser(app) as member, browser(app) as outsider:
        for i, client in enumerate((lead, member, outsider)):
            register(client, f"person{i}")
        op = "role_suggestion"
        path, job = structured(lead, None, op, member=member)
        url = choices(path, job)
        assert member.get(url).status_code == 404
        permit(lead, path, op)
        own_consent(lead, path, op)
        mine = grant(lead, path, job)
        assert "profile" in mine["own_material"]
        view = require(member.get(url), 200)
        assert set(view["own_material"]) == {"profile"}
        assert require(member.get(url.rsplit("/", 1)[0]), 200) == [view]
        assert outsider.get(url).status_code == 404
        own_consent(member, path, op)
        assert (
            command(
                member,
                url,
                "wrong-scope",
                policy_version=1,
                expected_version=0,
                allow=True,
                projection_version=mine["projection_version"],
                expires_at=(datetime.now(UTC) + timedelta(hours=1)).isoformat(),
            ).status_code
            == 409
        )
        claimed = jobs.claim()
        assert proof(jobs, jobs.context(*claimed, external=True)) is None
        grant(member, path, job)
        context = jobs.context(*claimed, external=True)
        signed = proof(jobs, context)
        assert signed.category == "personal" and len(signed.consent_refs) == 5
        own_consent(member, path, op, version=1, allow=False)
        assert not admit(jobs, claimed, context, hook=lambda *_: True)[1]
        assert usage_rows(jobs) == [("generate", "not_sent", None, 1)]


def test_foreign_parent_requires_exact_author_and_excludes_unrelated_history(settings):
    app, jobs, fake, _ = setup_dialogue(settings)
    with browser(app) as lead, browser(app) as member, browser(app) as peer:
        for i, client in enumerate((lead, member, peer)):
            register(client, f"actor{i}")
        path = create(lead)
        joined(lead, member, path)
        joined(lead, peer, path)
        url = messages(path, spaces(member, path)["team"])
        require(send(peer, url, "earlier", "NOT_A_SELECTED_PARENT"), 201)
        parent = require(send(member, url, "basis", "The integration runs once."), 201)
        question = require(send(lead, url, "ask", "How to check?", reply_to=parent["id"]), 201)
        job = require(request(lead, url, question), 202)
        permit(lead, path)
        own_consent(lead, path)
        grant(lead, path, job)
        assert peer.get(choices(path, job)).status_code == 404
        assert require(peer.get(path + "/external-processing/projections"), 200) == []
        own_consent(member, path)
        claimed = jobs.claim(dialogue=True)
        assert proof(jobs, jobs.context(*claimed, external=True)) is None
        personal = grant(member, path, job)
        assert personal["own_material"]["messages"] == [
            {"id": parent["id"], "text": parent["body"]}
        ]
        context = jobs.context(*claimed, external=True)
        assert "NOT_A_SELECTED_PARENT" not in context.text
        assert json.loads(context.text)["history"] == [
            {"body": parent["body"], "author_kind": "participant"}
        ]
        assert proof(jobs, context).category == "ordinary_project"
        call, sent = admit(jobs, claimed, context)
        assert sent and not fake.await_count
        with jobs.database.transaction() as repo:
            records = repo.connection.execute(
                "SELECT * FROM external_processing_receipts"
            ).fetchall()
            assert len(records) == 1
            assert not any(
                s in str(records) for s in (parent["body"], question["body"], claimed[1])
            )
        jobs.usage(call, None, "received")
        assert jobs.complete(*claimed, result={"body": "Response"}, prepared=context)


def test_group_summary_needs_authorized_origin_and_separate_opt_in_without_leaking_settings(
    settings,
):
    with ExitStack() as stack:
        app, jobs, fake, _, path, group, (lead, member, peer), ids = arrange(stack, settings)
        joined(lead, peer, path)
        grant_id, data = share(member, path, group, ids)
        question = group_message(lead, group, "request", "Summarize this specific quote")
        job = require(group_summary(lead, group, question, [grant_id]), 202)
        permit(lead, path)
        own_consent(lead, path)
        own_consent(member, path)
        assert member.get(choices(path, job)).status_code == 404
        grant(lead, path, job)
        assert peer.get(choices(path, job)).status_code == 404
        assert require(peer.get(path + "/external-processing/projections"), 200) == []
        claimed = jobs.claim(dialogue=True)
        assert proof(jobs, jobs.context(*claimed)) is None
        assert proof(jobs, jobs.context(*claimed, external=True)) is None
        approved = grant(member, path, job)
        assert approved["own_material"] == {
            "excerpts": [{"excerpt_id": grant_id, "text": data["selected"]}]
        }
        assert "NEIGHBOUR" not in str(approved)
        prepared = jobs.context(*claimed, external=True)
        assert data["selected"] in prepared.text
        assert not any(s in prepared.text for s in ("NEIGHBOUR", "private end", grant_id))
        assert proof(jobs, prepared).category == "personal"
        call, sent = admit(jobs, claimed, prepared)
        assert sent
        jobs.usage(call, None, "received")
        set_choice(member, choices(path, job), "withdraw", version=1, allow=False)
        assert not jobs.complete(*claimed, result={"body": "Secret derivation"}, prepared=prepared)
        assert "Secret derivation" not in lead.get(group + "/messages").text
        assert fake.await_count == 0


def test_unapproved_group_denied_before_untrusted_callback(settings):
    app, jobs, fake, _ = setup_dialogue(settings)
    with browser(app) as lead, browser(app) as member:
        register(lead, "lead")
        register(member, "member")
        _, group = group_for(lead, member)
        question = group_message(lead, group, "new", "Synthetic local question")
        accepted = require(answer(lead, group, question), 202)
        claimed = jobs.claim(dialogue=True)
        assert claimed[0] == accepted["id"]
        context = jobs.context(*claimed)
        assert proof(jobs, context) is None
        invoked = []

        def accept_any(*_):
            invoked.append(True)
            return True

        assert not admit(jobs, claimed, context, hook=accept_any)[1]
        assert invoked == []
        assert usage_rows(jobs) == [("generate", "not_sent", None, 1)]
        assert not fake.await_count


def test_private_memory_has_own_scoped_authorization_and_no_unselected_history(settings):
    from test_hako_memory_runtime import QUOTE, decide, propose, start

    app, jobs, fake, worker = setup_dialogue(settings)
    with browser(app) as lead, browser(app) as member:
        register(lead, "lead")
        register(member, "member")
        path = create(lead)
        joined(lead, member, path)
        private = messages(path, spaces(member, path)["private"])
        item, _ = propose(member, path, private, fake, worker)
        approved = require(decide(member, path, item, "accept", "personal"), 200)
        require(send(member, private, "another", "PRIVATE_UNRELATED"), 201)
        _, job = start(member, private, "next", "What are some Python patterns?")
        permit(lead, path)
        own_consent(member, path)
        claimed = jobs.claim(dialogue=True)
        assert proof(jobs, jobs.context(*claimed, external=True)) is None
        choice = grant(member, path, job)
        assert choice["own_material"]["memory"][0]["body"] == QUOTE
        assert lead.get(choices(path, job)).status_code == 404
        assert require(lead.get(path + "/external-processing/projections"), 200) == []
        context = jobs.context(*claimed, external=True)
        assert QUOTE in context.text and "PRIVATE_UNRELATED" not in context.text
        assert proof(jobs, context).category == "personal"
        require(decide(member, path, approved, "revoke", "forget"), 200)
        assert proof(jobs, context) is None
        assert jobs.reserve(*claimed, False, prepared=context) is None
        assert fake.await_count == 1


def test_v42_failed_upgrade_retains_legacy_choices_and_messages(settings, monkeypatch):
    from test_cases import manual

    with monkeypatch.context() as legacy:
        legacy.setattr(store, "SCHEMA_VERSION", 41)
        app, _ = enabled(settings)
        with browser(app) as lead:
            register(lead, "lead")
            path = create(lead)
            case = manual(lead, path)
            assert authorize_project(lead, path)["status"] == "accepted"
            authorize_case(lead, path, case)
            job = first_job(lead, path)
            db = app.state.auth.database
            with db.transaction() as repo:
                grants = repo.connection.execute(
                    "SELECT * FROM external_processing_consents"
                ).fetchall()
    with monkeypatch.context() as fault:
        fault.setattr(
            schema, "EXTERNAL_RECEIPT_SCHEMA", (*schema.EXTERNAL_RECEIPT_SCHEMA, "INVALID SQL")
        )
        with pytest.raises(sqlite3.OperationalError):
            db.initialize()
    with db.transaction() as repo:
        c = repo.connection
        assert c.execute("PRAGMA user_version").fetchone() == (41,)
        assert not c.execute(
            "SELECT name FROM sqlite_schema WHERE name='external_processing_receipts'"
        ).fetchall()
        assert c.execute("SELECT * FROM external_processing_consents").fetchall() == grants
        assert len(grants) == 3
    db.initialize()
    db.initialize()
    with db.transaction() as repo:
        c = repo.connection
        assert c.execute("PRAGMA user_version").fetchone() == (store.SCHEMA_VERSION,)
        assert c.execute("SELECT * FROM external_processing_consents").fetchall() == grants
        assert c.execute("SELECT id FROM ai_jobs").fetchall() == [(job["id"],)]
        assert c.execute("PRAGMA quick_check").fetchall() == [("ok",)]
        assert not c.execute("PRAGMA foreign_key_check").fetchall()


@pytest.mark.parametrize("reason", ["no_grant", "rules", "roster", "policy"])
def test_true_callback_cannot_approve_missing_or_stale_local_grant(settings, reason, monkeypatch):
    from unittest.mock import AsyncMock

    from test_cases import manual
    from test_hako import run
    from test_lobby import save_event

    from backend.ai.provider import GigaChatProvider
    from backend.services.hako_worker import Worker

    app, config = enabled(settings)
    jobs = app.state.hako_jobs
    transport = AsyncMock()
    with browser(app) as lead, browser(app) as another:
        register(lead, "lead")
        register(another, "other")
        path = create(lead)
        if reason == "rules":
            require(save_event(lead, path, constraints="Внешняя обработка запрещена"), 200)
        case = manual(lead, path)
        if reason != "no_grant":
            assert authorize_project(lead, path)["status"] == "accepted"
            authorize_case(lead, path, case)
        if reason == "roster":
            joined(lead, another, path)
        if reason == "policy":
            monkeypatch.setattr(processing, "CURRENT_POLICY", 2)
        assert run(
            Worker(jobs, GigaChatProvider(config, transport), external_admission=lambda *_: True)
        )
        transport.generate_reply.assert_not_awaited()
        assert usage_rows(jobs) == [("generate", "not_sent", None, 1)]
        assert require(lead.get(path + "/case"), 200)
