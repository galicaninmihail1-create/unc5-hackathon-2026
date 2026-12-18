import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from conftest import authenticated_client

from backend.ai.client import GigaChatClient
from backend.api.models import CoachAdvice, CoachMode, CoachRequest
from backend.main import create_app
from backend.services.errors import DomainError


class RecordingProvider:
    def __init__(self, advice):
        self.advice = advice
        self.calls = []

    async def advise(self, mode, message, context):
        self.calls.append((mode, message, context))
        return self.advice


def record_fake_advice(app, project_id, provider, mode, message):
    request = CoachRequest(mode=mode, message=message)
    context = app.state.projects.context(project_id)
    advice = asyncio.run(provider.advise(request.mode, message, context))
    return app.state.coach.record_advice(project_id, request, advice, context)


def test_ai_context_and_advice_do_not_modify_materials(settings):
    provider = RecordingProvider(
        CoachAdvice(
            summary="Уточните ценность продукта",
            questions=["Как измерите пользу?"],
            draft={"problem": "Предложение ИИ", "solution": "Тренер"},
        )
    )
    app = create_app(settings)
    with authenticated_client(app) as client:
        project = client.post("/api/v1/projects", json={"name": "Тренер"}).json()
        url = f"/api/v1/projects/{project['id']}"
        before = client.put(
            url + "/artifacts/canvas",
            json={
                "expected_version": 0,
                "data": {"problem": "Решение пользователя"},
            },
        ).json()
        client.post(url + "/tasks", json={"title": "Проверить API", "status": "done"})
        reply = record_fake_advice(app, project["id"], provider, "canvas", "Проверь Canvas")
        assert reply["advice"]["draft"]["problem"] == "Предложение ИИ"
        assert client.get(url + "/artifacts/canvas").json() == before
        assert len(client.get(url + "/coach").json()) == 1
        mode, message, context = provider.calls[0]
        assert mode == CoachMode.CANVAS
        assert message == "Проверь Canvas"
        assert context["project"]["id"] == project["id"]
        assert context["artifacts"]["canvas"]["problem"] == "Решение пользователя"
        assert context["progress"]["done"] == 1
        assert "openrouter_api_key" not in json.dumps(context)
        # A draft is applied only through an explicit, version-checked material save.
        applied = client.put(
            url + "/artifacts/canvas",
            json={
                "expected_version": before["version"],
                "data": reply["advice"]["draft"],
            },
        )
        assert applied.status_code == 200
        assert applied.json()["version"] == 2


def test_unconfigured_ai_preserves_project(client, project):
    url = f"/api/v1/projects/{project['id']}"
    response = client.post(url + "/coach", json={"mode": "idea", "message": "Помоги"})
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "legacy_coach_disabled"
    assert client.get(url).json() == project
    assert client.get(url + "/coach").json() == []


@pytest.mark.parametrize(
    "mode,draft",
    [
        ("canvas", {"unknown_field": "Неверная схема"}),
        ("backlog", {"title": "Произвольная задача"}),
        (
            "user_research",
            {
                "conclusions": "Вымышленные выводы",
                "observations": [
                    {
                        "method": "interview",
                        "source": "Выдуманный источник",
                        "findings": "Сгенерировано",
                    }
                ],
            },
        ),
    ],
)
def test_invalid_or_fabricated_draft_is_rejected(settings, mode, draft):
    provider = RecordingProvider(CoachAdvice(summary="Совет", draft=draft))
    app = create_app(settings)
    with authenticated_client(app) as client:
        project = client.post("/api/v1/projects", json={"name": "Test"}).json()
        url = f"/api/v1/projects/{project['id']}"
        with pytest.raises(DomainError) as error:
            record_fake_advice(app, project["id"], provider, mode, "Проверь")
        assert error.value.status == 502
        assert client.get(url + "/coach").json() == []


def test_provider_never_creates_confirmed_research(settings):
    provider = RecordingProvider(
        CoachAdvice(
            summary="Гипотеза",
            draft={
                "hypotheses": [
                    {
                        "statement": "Студентам нужен тренер",
                        "status": "confirmed",
                        "evidence": "Выдумано",
                    }
                ]
            },
        )
    )
    app = create_app(settings)
    with authenticated_client(app) as client:
        project = client.post("/api/v1/projects", json={"name": "Test"}).json()
        reply = record_fake_advice(app, project["id"], provider, "research_plan", "План")
        hypothesis = reply["advice"]["draft"]["hypotheses"][0]
        assert hypothesis["status"] == "unverified"
        assert hypothesis["evidence"] == ""


def sdk_client(monkeypatch, timeout=1.0):
    monkeypatch.setenv("GIGACHAT_CREDENTIALS", "test-token")
    client = GigaChatClient(timeout=timeout)
    sdk = AsyncMock()
    sdk.__aenter__.return_value = sdk
    monkeypatch.setattr(client, "_get_sdk_client", lambda: sdk)
    return client, sdk


@pytest.mark.parametrize(
    "status,expected_status,expected_code",
    [(429, 429, "ai_rate_limited"), (401, 503, "ai_unavailable"), (500, 503, "ai_unavailable")],
)
def test_provider_error_mapping(monkeypatch, status, expected_status, expected_code):
    from backend.ai.client import AIClientError

    client, sdk = sdk_client(monkeypatch)
    sdk.achat.side_effect = httpx.HTTPStatusError(
        "secret",
        request=httpx.Request("GET", "https://example.test"),
        response=httpx.Response(status),
    )
    with pytest.raises(AIClientError) as error:
        asyncio.run(client.generate_reply("system", "question"))
    assert error.value.status == expected_status
    assert error.value.code == expected_code
    assert "secret" not in str(error.value)


def test_tls_verification_error_is_mapped_to_connect_failed(monkeypatch):
    from backend.ai.client import AIClientError

    class CertificateVerificationError(Exception):
        pass

    client, sdk = sdk_client(monkeypatch)
    sdk.achat.side_effect = CertificateVerificationError("CERTIFICATE_VERIFY_FAILED")
    with pytest.raises(AIClientError) as error:
        asyncio.run(client.generate_reply("system", "question"))
    assert error.value.status == 503
    assert error.value.code == "ai_connect_failed"
    assert "CERTIFICATE_VERIFY_FAILED" not in str(error.value)


def test_provider_payload_and_structured_response(monkeypatch):
    client, sdk = sdk_client(monkeypatch)
    sdk.achat.return_value = SimpleNamespace(
        choices=[
            SimpleNamespace(
                finish_reason="stop", message=SimpleNamespace(content='{"summary":"Test"}')
            )
        ]
    )
    result = asyncio.run(client.generate_reply("system", json.dumps({"project": "test"})))
    payload = sdk.achat.call_args.args[0]
    assert payload.model == client.model
    assert payload.messages[0].content == "system"
    assert json.loads(payload.messages[1].content) == {"project": "test"}
    assert json.loads(result.text)["summary"] == "Test"


def test_timeout_and_unconfirmed_quota_fail_closed(monkeypatch):
    from backend.ai.client import AIClientError
    from backend.ai.provider import GigaChatProvider
    from backend.config import Settings

    client, sdk = sdk_client(monkeypatch, timeout=0.01)

    async def slow_reply(payload):
        await asyncio.sleep(0.1)

    sdk.achat.side_effect = slow_reply
    with pytest.raises(AIClientError) as error:
        asyncio.run(client.generate_reply("system", "question"))
    assert error.value.status == 504
    sdk.achat.reset_mock()
    denied = GigaChatProvider(
        Settings(hako_enabled=True, gigachat_free_quota_confirmed=False), client
    )
    with pytest.raises(DomainError) as error:
        asyncio.run(denied.analyze_case("question", None))
    assert error.value.code == "ai_not_configured"
    sdk.achat.assert_not_called()


@pytest.mark.parametrize("legacy_flag", ["true", "false"])
def test_legacy_generation_is_disabled_but_history_is_readable(settings, monkeypatch, legacy_flag):
    from backend.ai.provider import GigaChatProvider
    from backend.config import Settings

    monkeypatch.setenv("LEGACY_COACH_DISABLED", legacy_flag)
    monkeypatch.setenv("HAKO_ENABLED", "true")
    monkeypatch.setenv("GIGACHAT_FREE_QUOTA_CONFIRMED", "true")
    monkeypatch.setenv("HAKO_DAILY_REQUESTS", "0")
    monkeypatch.setenv("DATABASE_PATH", settings.database_path)
    outbound = AsyncMock(side_effect=AssertionError("A legacy request must not invoke a model"))
    monkeypatch.setattr(GigaChatProvider, "send_prompt", outbound)
    app = create_app(Settings.from_env())
    with authenticated_client(app) as client:
        project = client.post("/api/v1/projects", json={"name": "History"}).json()
        root = f"/api/v1/projects/{project['id']}"
        historical = record_fake_advice(
            app, project["id"], RecordingProvider(CoachAdvice(summary="History")), "progress", "Old"
        )
        denied = client.post(root + "/coach", json={"mode": "progress", "message": "New"})
        assert denied.status_code == 503
        assert denied.json()["error"]["code"] == "legacy_coach_disabled"
        outbound.assert_not_called()
        assert client.get(root + "/coach").json()[0]["id"] == historical["id"]
        with app.state.projects.database.transaction() as repo:
            assert repo.connection.execute("SELECT COUNT(*) FROM ai_usage").fetchone()[0] == 0
