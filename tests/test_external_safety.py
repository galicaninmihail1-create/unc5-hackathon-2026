"""F-05. Synthetic negative vectors only. No outbound socket or real credentials."""

import base64
import json
import ssl
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from test_auth import browser, register
from test_cases import manual
from test_conversations import get_history, messages, require, send, spaces
from test_external_handoff import authorized, charged
from test_external_processing import authorize_case, authorize_project
from test_external_projection import choices, grant, own_consent, permit
from test_external_revocation import synthetic
from test_hako import Fake, enabled, first_job, run
from test_hako_dialogue import request, setup_dialogue, state_url
from test_hako_dispatch import usage_rows
from test_memberships import create

from backend.ai.case_analysis import AnalysisReply
from backend.ai.provider import GigaChatProvider
from backend.services import external_processing as grants
from backend.services.errors import DomainError
from backend.services.hako_worker import Worker


def encoded_label():
    return base64.b64encode(b"password: fixture").decode()


@pytest.mark.parametrize(
    "sensitive",
    [
        "api\u200b-key : fixture",
        "p%2561ssword%253Dfixture",
        r"cook\u0069e\u003dsynthetic",
        "authorization&#58; fixture",
        "AUTHORIZATION ： redacted",
        "URL https://fictional.example.invalid/?pass=fixture",
        "field with spaces: " + encoded_label(),
        "token%3Afixture",
        "Set-cookie: fixture",
        "Пароль — СИНТЕТИЧЕСКИЙ",
        "номер банковской карты " + "0000 " * 4,
        "payment " + "0000." * 3 + "0000",
        "cvv: 000",
        "только для служебного пользования",
        "Для этого кейса использование ИИ запрещено",
        "Do not send to external AI providers.",
        "not for external processing",
        'sensitive {"phone": "fixture"}',
        "staff@example.invalid",
        "передача данных запрещена",
        "-----BEGIN " + "PRIVATE KEY-----",
    ],
)
def test_p11_reject_sensitive_projection_without_echo(sensitive):
    with pytest.raises(DomainError) as error:
        grants.check_projection({"project": [{"text": sensitive}]})
    assert error.value.code == "ai_context_restricted"
    assert sensitive not in error.value.message


@pytest.mark.parametrize("value", [b"archive", object(), {42: "synthetic"}, float("nan")])
def test_unknown_or_non_json_material_is_never_an_ordinary_projection(value):
    with pytest.raises(DomainError) as error:
        grants.check_projection({"material": [value]})
    assert error.value.code == "ai_context_restricted"


@pytest.mark.parametrize("category", ["unknown", "confidential", "ordinary_project"])
def test_processor_callback_cannot_change_private_category(settings, category):
    with authorized(settings) as (jobs, lead, path, url, job, reply):

        def changed(conn, prepared):
            approval = grants.evidence(conn, prepared)
            assert approval.category == "personal"
            return replace(approval, category=category)

        assert run(Worker(jobs, Fake(), offline_reply=reply, external_admission=changed))
        reply.assert_not_awaited()
        assert usage_rows(jobs) == [("generate", "not_sent", None, 1)]
        assert require(lead.get(state_url(url, job)))["response_id"] is None


def test_p11_no_authorization_no_transmission_and_manual_use_survives(settings):
    app, jobs, reply, _ = setup_dialogue(settings)
    with browser(app) as lead:
        register(lead, "lead")
        path = create(lead)
        url = messages(path, spaces(lead, path)["private"])
        permit(lead, path)
        own_consent(lead, path)
        restricted = require(send(lead, url, "raw", "diagnostic: " + encoded_label()), 201)
        job = require(request(lead, url, restricted), 202)
        response = lead.get(choices(path, job))
        assert response.status_code == 422 and encoded_label() not in response.text
        assert run(synthetic(jobs, reply))
        reply.assert_not_awaited()
        assert charged(jobs) == 0
        assert get_history(lead, url)["messages"] == [restricted]
        ordinary = require(send(lead, url, "plain", "Explain how cookies work."), 201)
        replacement = require(request(lead, url, ordinary, "ordinary"), 202)
        grant(lead, path, replacement)
        assert run(synthetic(jobs, reply))
        reply.assert_awaited_once()
        assert encoded_label() not in str(reply.await_args)


def test_p10_forbidden_provider_output_never_goes_to_chat_or_repair_prompt(settings):
    with authorized(settings) as (jobs, lead, path, url, job, reply):
        marker = "Set-Cookie: synthetic-response"
        reply.return_value = AnalysisReply(json.dumps({"body": marker}))
        assert run(synthetic(jobs, reply))
        assert reply.await_count == 2
        assert marker not in str(reply.await_args_list)
        assert marker not in str(get_history(lead, url))
        assert charged(jobs) == 2
        assert require(lead.get(state_url(url, job)))["state"] == "failed"
        assert not run(synthetic(jobs, reply))


def test_p08_simulated_tls_refusal_and_no_real_client_permit(settings, monkeypatch):
    app, config = enabled(settings)
    jobs = app.state.hako_jobs
    with browser(app) as lead:
        register(lead, "lead")
        path = create(lead)
        case = manual(lead, path)
        authorize_project(lead, path)
        authorize_case(lead, path, case)
        provider = GigaChatProvider(config)
        probe = AsyncMock()
        monkeypatch.setattr(provider, "send_prompt", probe)
        assert run(Worker(jobs, provider, external_admission=grants.evidence))
        probe.assert_not_awaited()
        assert charged(jobs) == 0
        other = create(lead, "Separate authorized example")
        item = manual(lead, other)
        authorize_project(lead, other)
        authorize_case(lead, other, item)
        refused = Fake(ssl.SSLCertVerificationError("SYNTHETIC_TLS_DETAIL"))
        worker = Worker(jobs, refused, external_admission=grants.evidence)
        assert run(worker)
        jobs.clock.move(10)
        assert not run(worker)
        assert len(refused.calls) == 1
        status = first_job(lead, other)
        assert status["state"] == "failed" and "SYNTHETIC_TLS_DETAIL" not in str(status)
        assert require(lead.get(other + "/proposals")) == []


@pytest.mark.parametrize("kind", ["false_client", "real_type", "model_mismatch"])
def test_adapter_fallback_and_mismatched_model_cannot_use_local_consents(
    settings, monkeypatch, kind
):
    from backend.ai.client import GigaChatClient

    app, config = enabled(settings)
    jobs = app.state.hako_jobs
    # No constructor reads secrets. No adapter send is allowed, even on regression.
    client = (
        False
        if kind == "false_client"
        else (object.__new__(GigaChatClient) if kind == "real_type" else AsyncMock())
    )
    if kind == "model_mismatch":
        config = replace(config, hako_model="other-synthetic-model")
    adapter = GigaChatProvider(config, client)
    probe = AsyncMock()
    monkeypatch.setattr(adapter, "send_prompt", probe)
    with browser(app) as lead:
        register(lead, "lead")
        path = create(lead)
        case = manual(lead, path)
        authorize_project(lead, path)
        authorize_case(lead, path, case)
        assert run(Worker(jobs, adapter, external_admission=grants.evidence))
        probe.assert_not_awaited()
        assert usage_rows(jobs) == [("generate", "not_sent", None, 1)]
        assert charged(jobs) == 0
