"""The future processor seam uses the same ACL, lease and explicit consents as HTTP."""

import json
from unittest.mock import AsyncMock

import pytest
from test_auth import browser, register
from test_cases import manual
from test_governance import command, offer
from test_hako import analysis, enabled, first_job, run, start
from test_hako_dispatch import usage_rows
from test_lobby import joined
from test_memberships import create
from test_verification import require

from backend.ai.case_analysis import AnalysisReply
from backend.ai.provider import GigaChatProvider
from backend.services import external_processing as processing
from backend.services.hako_worker import Worker


def set_choice(client, endpoint, key, *, version=0, allow=True):
    return require(
        command(client, endpoint, key, expected_version=version, policy_version=1, allow=allow), 200
    )


def authorize_project(lead, path):
    return offer(
        lead,
        path + "/governance",
        "project-consent",
        "external_transfer",
        {
            "expected_version": 0,
            "policy_version": 1,
            "allow": True,
            "reason": "Human scope decision for the synthetic case",
        },
    )


def authorize_case(lead, path, case):
    consent = path + "/external-processing/consent"
    set_choice(lead, consent, "allow-actor")
    source = consent + "?case_version_id=" + case["id"]
    set_choice(lead, source, "allow-source")
    return source


def test_each_independent_consent_is_required_and_manual_access_survives(settings):
    app, config = enabled(settings)
    jobs = app.state.hako_jobs
    transport = AsyncMock()
    with browser(app) as lead, browser(app) as member:
        register(lead, "lead")
        register(member, "member")
        path = create(lead)
        joined(lead, member, path)
        case = manual(lead, path)
        root = path + "/external-processing"
        assert require(lead.get(root + "/policy"), 200)["processing_enabled"] is False
        personal = set_choice(lead, root + "/consent", "personal")
        assert personal["policy_version"] == 1
        assert set_choice(lead, root + "/consent", "personal") == personal
        assert (
            command(
                lead,
                root + "/consent",
                "stale-policy",
                expected_version=1,
                policy_version=0,
                allow=True,
            ).status_code
            == 409
        )
        source = root + "/consent?case_version_id=" + case["id"]
        assert member.get(source).status_code == 404
        assert (
            command(
                member, source, "foreign", expected_version=0, policy_version=1, allow=True
            ).status_code
            == 404
        )
        set_choice(lead, source, "source")
        require(start(lead, path, case), 202)
        assert run(
            Worker(
                jobs, GigaChatProvider(config, transport), external_admission=processing.evidence
            )
        )
        transport.generate_reply.assert_not_awaited()
        assert usage_rows(jobs) == [("generate", "not_sent", None, 1)]
        assert (
            set_choice(lead, root + "/consent", "refuse", version=1, allow=False)["status"]
            == "refused"
        )
        assert require(lead.get(path + "/case"), 200)


@pytest.mark.parametrize(
    "outcome", ["success", "reopt_in_before_publication", "revoke_before_repair"]
)
def test_scoped_attestation_rechecks_consent_versions_on_repair_and_publication(settings, outcome):
    app, config = enabled(settings)
    jobs = app.state.hako_jobs
    transport = AsyncMock()
    with browser(app) as lead:
        register(lead, "lead")
        path = create(lead)
        case = manual(lead, path)
        assert authorize_project(lead, path)["status"] == "accepted"
        source = authorize_case(lead, path, case)
        require(start(lead, path, case), 202)
        seen = []

        async def send(_system, _user, **_kwargs):
            if outcome != "success":
                set_choice(lead, source, "withdraw", version=1, allow=False)
                if outcome == "reopt_in_before_publication":
                    set_choice(lead, source, "new-consent", version=2)
            return AnalysisReply(
                "invalid" if outcome == "revoke_before_repair" else json.dumps(analysis())
            )

        def admission(conn, context):
            result = processing.evidence(conn, context)
            seen.append(result)
            return result

        transport.generate_reply.side_effect = send
        assert run(Worker(jobs, GigaChatProvider(config, transport), external_admission=admission))
        assert transport.generate_reply.await_count == 1
        assert seen[0].actor_id == first_job(lead, path)["actor_id"]
        assert seen[0].consent_versions == (1, 1, 1)
        if outcome == "success":
            assert first_job(lead, path)["state"] == "succeeded"
            assert len(require(lead.get(path + "/proposals"), 200)) == 1
        else:
            assert require(lead.get(path + "/proposals"), 200) == []
            if outcome == "revoke_before_repair":
                assert usage_rows(jobs)[-1][:2] == ("repair", "not_sent")
                assert seen[-1] is None
            else:
                assert first_job(lead, path)["state"] == "stale"
                assert seen[-1].consent_versions == (1, 1, 3)


def test_current_source_digest_and_project_revocation_fail_closed(settings):
    app, config = enabled(settings)
    jobs = app.state.hako_jobs
    transport = AsyncMock()
    with browser(app) as lead:
        register(lead, "lead")
        path = create(lead)
        case = manual(lead, path)
        assert authorize_project(lead, path)["status"] == "accepted"
        authorize_case(lead, path, case)
        endpoint = path + "/external-processing/project/revocation"
        assert (
            set_choice(lead, endpoint, "withdraw-project", version=1, allow=False)["status"]
            == "refused"
        )
        require(start(lead, path, case), 202)
        assert run(
            Worker(
                jobs, GigaChatProvider(config, transport), external_admission=processing.evidence
            )
        )
        transport.generate_reply.assert_not_awaited()
        assert first_job(lead, path)["state"] == "failed"


@pytest.mark.parametrize(
    ("space", "stage"),
    [("team", "send"), ("private", "dispatch"), ("private", "repair"), ("team", "publication")],
)
def test_dialogue_consent_is_bound_to_source_category_audience_and_lease(settings, space, stage):
    from test_conversations import messages, send, spaces
    from test_hako_dialogue import request, setup_dialogue, state_url

    app, jobs, _, _ = setup_dialogue(settings)
    with browser(app) as lead, browser(app) as member:
        register(lead, "lead")
        register(member, "member")
        path = create(lead)
        joined(lead, member, path)
        endpoint = path + "/external-processing/dialogue/consent"
        assert (
            require(lead.get(path + "/external-processing/dialogue/policy"), 200)[
                "processing_enabled"
            ]
            is False
        )
        url = messages(path, spaces(lead, path)[space])
        source = require(send(lead, url, "source", "Explain the ordinary work step."), 201)
        source_endpoint = endpoint + "?message_id=" + source["id"]
        assert member.get(source_endpoint).status_code == 404
        queued = require(request(lead, url, source, "queued"), 202)
        job, token = jobs.claim(dialogue=True)
        assert job == queued["id"]
        prepared = jobs.context(job, token)
        with jobs.database.transaction() as repo:
            assert processing.evidence(repo.connection, prepared) is None
        assert authorize_project(lead, path)["status"] == "accepted"
        set_choice(lead, path + "/external-processing/consent", "case-purpose-only")
        assert (
            offer(
                lead,
                path + "/governance",
                "dialogue-consent",
                "external_dialogue_transfer",
                {
                    "expected_version": 0,
                    "policy_version": 1,
                    "allow": True,
                    "reason": "Authorize minimal synthetic dialogue only",
                },
            )["status"]
            == "accepted"
        )
        set_choice(lead, source_endpoint, "source-consent")
        with jobs.database.transaction() as repo:
            assert processing.evidence(repo.connection, prepared) is None
        set_choice(lead, endpoint, "dialogue-opt-in")
        with jobs.database.transaction() as repo:
            proof = processing.evidence(repo.connection, prepared)
        assert proof.message_id == source["id"] and proof.operation == "conversation"
        assert proof.category == ("ordinary_project" if space == "team" else "personal")
        assert bool(proof.audience_digest) == (space == "team")

        def admit(conn, context):
            return processing.evidence(conn, context) == proof

        if stage == "dispatch":
            set_choice(lead, source_endpoint, "pre-dispatch-revoke", version=1, allow=False)
        call = jobs.reserve(job, token, False, prepared=prepared)
        assert call
        authorized = jobs.authorize_dispatch(
            job, token, call, prepared, repair=False, external_admission=admit
        )
        assert authorized == (stage != "dispatch")
        if stage == "dispatch":
            assert usage_rows(jobs)[-1][:2] == ("generate", "not_sent")
            return
        assert not jobs.authorize_dispatch(
            job, token, call, prepared, repair=False, external_admission=admit
        )
        if stage in {"repair", "publication"}:
            set_choice(lead, source_endpoint, "withdraw", version=1, allow=False)
            set_choice(lead, source_endpoint, "new-consent", version=2)
        jobs.usage(call, None, "invalid_json" if stage == "repair" else "received")
        if stage == "repair":
            repair = jobs.reserve(job, token, True, prepared=prepared)
            assert repair and not jobs.authorize_dispatch(
                job, token, repair, prepared, repair=True, external_admission=admit
            )
            assert usage_rows(jobs)[-1][:2] == ("repair", "not_sent")
        else:
            assert jobs.complete(
                job,
                token,
                result={"body": "Synthetic response"},
                prepared=prepared,
                external_admission=admit,
            ) == (stage == "send")
            state = require(lead.get(state_url(url, queued)), 200)
            assert bool(state["response_id"]) == (stage == "send")
        derived = require(send(lead, url, "next", "Another message"), 201)
        assert (
            command(
                lead,
                endpoint + "?message_id=" + derived["id"],
                "derived",
                expected_version=0,
                policy_version=1,
                allow=True,
            ).status_code
            == 409
        )


def test_marked_sensitive_or_payment_content_cannot_receive_message_consent(settings):
    from test_conversations import messages, send, spaces
    from test_hako_dialogue import setup_dialogue

    app, _, _, _ = setup_dialogue(settings)
    with browser(app) as lead:
        register(lead, "lead")
        for index, text in enumerate(
            ("This is confidential: a synthetic note.", "Synthetic card " + "4242 " * 3 + "4242")
        ):
            path = create(lead, "Synthetic safety project")
            url = messages(path, spaces(lead, path)["private"])
            source = require(send(lead, url, f"source-{index}", text), 201)
            response = command(
                lead,
                path + "/external-processing/dialogue/consent?message_id=" + source["id"],
                f"deny-{index}",
                expected_version=0,
                policy_version=1,
                allow=True,
            )
            assert require(response, 422)["error"]["code"] == "ai_context_restricted"


@pytest.mark.parametrize("revoke_first", [False, True])
def test_two_local_admissions_and_revocation_serialize_single_reservation(settings, revoke_first):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier, Event

    from test_conversations import messages, send, spaces
    from test_hako_dialogue import request, setup_dialogue, state_url

    app, jobs, fake, _ = setup_dialogue(settings)
    with browser(app) as lead:
        register(lead, "lead")
        path = create(lead)
        endpoint = path + "/external-processing/dialogue/consent"
        assert (
            offer(
                lead,
                path + "/governance",
                "dialogue-consent",
                "external_dialogue_transfer",
                {
                    "expected_version": 0,
                    "policy_version": 1,
                    "allow": True,
                    "reason": "Authorize minimal synthetic source",
                },
            )["status"]
            == "accepted"
        )
        url = messages(path, spaces(lead, path)["private"])
        source = require(send(lead, url, "race", "Can you explain this work step?"), 201)
        source_endpoint = endpoint + "?message_id=" + source["id"]
        set_choice(lead, endpoint, "personal")
        set_choice(lead, source_endpoint, "source")
        requested = require(request(lead, url, source, "answer"), 202)
        job, token = jobs.claim(dialogue=True)
        prepared = jobs.context(job, token)
        with jobs.database.transaction() as repo:
            original = processing.evidence(repo.connection, prepared)
        assert original is not None
        call = jobs.reserve(job, token, False, prepared=prepared)
        assert call and jobs.reserve(job, token, False, prepared=prepared) is None

        start = Barrier(3)
        ordered = Event()

        def dispatch():
            start.wait(timeout=5)
            if revoke_first:
                assert ordered.wait(5)
            ok = jobs.authorize_dispatch(
                job,
                token,
                call,
                prepared,
                repair=False,
                external_admission=lambda conn, data: processing.evidence(conn, data) == original,
            )
            if ok:
                ordered.set()
            return ok

        def revoke():
            start.wait(timeout=5)
            if not revoke_first:
                assert ordered.wait(5)
            verdict = set_choice(lead, source_endpoint, "withdraw", version=1, allow=False)
            ordered.set()
            return verdict["status"]

        with ThreadPoolExecutor(max_workers=3) as pool:
            authorizers = [pool.submit(dispatch) for _ in range(2)]
            withdrawal = pool.submit(revoke)
            assert withdrawal.result(timeout=10) == "refused"
            assert sum(response.result(timeout=10) for response in authorizers) == (
                0 if revoke_first else 1
            )
        if revoke_first:
            assert usage_rows(jobs)[-1][:2] == ("generate", "not_sent")
        else:
            assert usage_rows(jobs)[-1][:2] == ("generate", "dispatch_authorized")
            jobs.usage(call, None, "received")
            assert not jobs.complete(
                job,
                token,
                result={"body": "Discarded synthetic reply"},
                prepared=prepared,
                external_admission=lambda conn, data: processing.evidence(conn, data) == original,
            )
        assert require(lead.get(state_url(url, requested)), 200)["response_id"] is None
        assert fake.await_count == 0
