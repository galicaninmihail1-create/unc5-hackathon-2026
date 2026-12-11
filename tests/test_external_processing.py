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
