import asyncio
import json

import httpx
import pytest
from conftest import authenticated_client

from backend.ai.provider import OpenRouterProvider
from backend.api.models import CoachAdvice, CoachMode
from backend.config import Settings
from backend.main import create_app
from backend.services.errors import DomainError


def test_invalid_optional_settings_keep_the_backend_usable(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_PATH", "")
    monkeypatch.setenv("AI_TIMEOUT_SECONDS", "")
    defaults = Settings.from_env()
    assert defaults.database_path == Settings.database_path
    assert defaults.ai_timeout_seconds == 45
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "config.sqlite3"))
    for raw in ("unknown", "nan", "inf", "0", "-1"):
        monkeypatch.setenv("AI_TIMEOUT_SECONDS", raw)
        assert Settings.from_env().ai_timeout_seconds == 45
    with authenticated_client(create_app()) as client:
        assert client.post("/api/v1/projects", json={"name": "Проверка"}).status_code == 201
    monkeypatch.setenv("AI_TIMEOUT_SECONDS", "2.5")
    assert Settings.from_env().ai_timeout_seconds == 2.5


def test_research_draft_preserves_recorded_evidence(settings):
    confirmed = {
        "statement": "Студентам нужен наставник",
        "validation_criteria": "Три интервью",
        "status": "confirmed",
        "evidence": "Проверено командой по записям интервью",
    }
    rejected = confirmed | {"statement": "Нужны push-уведомления", "status": "rejected"}
    pending = confirmed | {"statement": "Нужна библиотека", "status": "unverified"}
    revised = confirmed | {"validation_criteria": "Новые критерии"}

    class Provider:
        async def advise(self, mode, message, context):
            return CoachAdvice(
                summary="Предложение",
                draft={"hypotheses": [confirmed | {"evidence": "Ответ модели"}, revised]},
            )

    with authenticated_client(create_app(settings, Provider())) as client:
        project = client.post("/api/v1/projects", json={"name": "Проверка"}).json()
        root = f"/api/v1/projects/{project['id']}"
        artifact = root + "/artifacts/research_plan"
        original = {"hypotheses": [confirmed, rejected, pending]}
        saved = client.put(artifact, json={"data": original, "expected_version": 0}).json()
        reply = client.post(root + "/coach", json={"mode": "research_plan", "message": "Дополни"})
        assert reply.status_code == 200, reply.text
        reply = reply.json()
        draft = reply["advice"]["draft"]
        assert confirmed in draft["hypotheses"]
        assert rejected in draft["hypotheses"]
        assert pending in draft["hypotheses"]
        assert revised | {"evidence": "", "status": "unverified"} in draft["hypotheses"]
        assert len(draft["hypotheses"]) == 4
        assert client.get(artifact).json() == saved
        applied = client.put(
            artifact, json={"data": draft, "expected_version": reply["base_version"]}
        )
        assert applied.status_code == 200
        assert applied.json()["data"] == draft


@pytest.mark.parametrize(
    "body, expected_status",
    [
        ({"error": {"code": 429, "message": "Internal provider detail"}}, 429),
        (
            {
                "choices": [
                    {
                        "error": {"code": 504},
                        "finish_reason": "error",
                        "message": {"content": '{"summary":"Partial"}'},
                    }
                ]
            },
            504,
        ),
        (
            {
                "choices": [
                    {"finish_reason": "error", "message": {"content": '{"summary":"Partial"}'}}
                ]
            },
            503,
        ),
        (
            {
                "choices": [
                    {"finish_reason": "length", "message": {"content": '{"summary":"Partial"}'}}
                ]
            },
            502,
        ),
    ],
)
def test_generation_failure_does_not_save_partial_advice(tmp_path, body, expected_status):
    settings = Settings(
        database_path=str(tmp_path / "ai.sqlite3"),
        openrouter_api_key="test-key",
        openrouter_model="example/model:free",
    )
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=body))
    with authenticated_client(
        create_app(settings, OpenRouterProvider(settings, transport))
    ) as client:
        project = client.post("/api/v1/projects", json={"name": "Проверка"}).json()
        coach = f"/api/v1/projects/{project['id']}/coach"
        result = client.post(coach, json={"mode": "progress", "message": "Итоги"})
        assert result.status_code == expected_status, result.text
        assert "Internal provider detail" not in result.text
        assert client.get(coach).json() == []


def test_provider_enforces_overall_deadline():
    async def slow_generation(request):
        await asyncio.sleep(0.1)
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": json.dumps({"summary": "Поздний ответ"})}}]},
        )

    settings = Settings(
        openrouter_api_key="test-key",
        openrouter_model="example/model:free",
        ai_timeout_seconds=0.01,
    )
    provider = OpenRouterProvider(settings, httpx.MockTransport(slow_generation))
    with pytest.raises(DomainError) as error:
        asyncio.run(provider.advise(CoachMode.DEMO, "Помоги", {}))
    assert error.value.code == "ai_timeout"
    assert error.value.status == 504
