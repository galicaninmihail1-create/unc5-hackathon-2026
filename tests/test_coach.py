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


class RecordingProvider:
    def __init__(self, advice):
        self.advice = advice
        self.calls = []

    async def advise(self, mode, message, context):
        self.calls.append((mode, message, context))
        return self.advice


def test_ai_context_and_advice_do_not_modify_materials(settings):
    provider = RecordingProvider(
        CoachAdvice(
            summary="Уточните ценность продукта",
            questions=["Как измерите пользу?"],
            draft={"problem": "Предложение ИИ", "solution": "Тренер"},
        )
    )
    with authenticated_client(create_app(settings, provider)) as client:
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
        response = client.post(url + "/coach", json={"mode": "canvas", "message": "Проверь Canvas"})
        assert response.status_code == 200, response.text
        assert response.json()["advice"]["draft"]["problem"] == "Предложение ИИ"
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
                "data": response.json()["advice"]["draft"],
            },
        )
        assert applied.status_code == 200
        assert applied.json()["version"] == 2


def test_unconfigured_ai_preserves_project(client, project):
    url = f"/api/v1/projects/{project['id']}"
    response = client.post(url + "/coach", json={"mode": "idea", "message": "Помоги"})
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "ai_not_configured"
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
    with authenticated_client(create_app(settings, provider)) as client:
        project = client.post("/api/v1/projects", json={"name": "Test"}).json()
        url = f"/api/v1/projects/{project['id']}"
        response = client.post(url + "/coach", json={"mode": mode, "message": "Проверь"})
        assert response.status_code == 502, response.text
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
    with authenticated_client(create_app(settings, provider)) as client:
        project = client.post("/api/v1/projects", json={"name": "Test"}).json()
        url = f"/api/v1/projects/{project['id']}"
        response = client.post(url + "/coach", json={"mode": "research_plan", "message": "План"})
        assert response.status_code == 200, response.text
        hypothesis = response.json()["advice"]["draft"]["hypotheses"][0]
        assert hypothesis["status"] == "unverified"
        assert hypothesis["evidence"] == ""


def provider_settings():
    return Settings(openrouter_api_key="test-key-not-real", openrouter_model="example/test:free")


@pytest.mark.parametrize(
    "status,body,expected_status,expected_code",
    [
        (429, {}, 429, "ai_rate_limited"),
        (401, {"error": {"message": "secret"}}, 503, "ai_unavailable"),
        (500, {}, 503, "ai_unavailable"),
        (200, {"choices": []}, 502, "ai_invalid_response"),
        (200, {"choices": [{"message": {"content": "not json"}}]}, 502, "ai_invalid_response"),
        (
            200,
            {"choices": [{"message": {"content": '{"summary":""}'}}]},
            502,
            "ai_invalid_response",
        ),
    ],
)
def test_provider_error_mapping(status, body, expected_status, expected_code):
    provider = OpenRouterProvider(
        provider_settings(),
        httpx.MockTransport(lambda request: httpx.Response(status, json=body)),
    )
    with pytest.raises(DomainError) as error:
        asyncio.run(provider.advise(CoachMode.IDEA, "Помоги", {}))
    assert error.value.status == expected_status
    assert error.value.code == expected_code
    assert "secret" not in error.value.message
    assert "test-key" not in error.value.message


def test_provider_payload_and_structured_response():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "summary": "Уточните проблему",
                                    "questions": ["Кому это нужно?"],
                                }
                            )
                        }
                    }
                ]
            },
        )

    provider = OpenRouterProvider(provider_settings(), httpx.MockTransport(handler))
    result = asyncio.run(provider.advise(CoachMode.IDEA, "Помоги", {"project": {"name": "Test"}}))
    assert result.summary == "Уточните проблему"
    assert requests[0].url == "https://openrouter.ai/api/v1/chat/completions"
    payload = json.loads(requests[0].content)
    assert payload["model"].endswith(":free")
    assert payload["provider"]["allow_fallbacks"] is False
    assert payload["provider"]["max_price"] == {"prompt": 0, "completion": 0, "request": 0}
    assert payload["response_format"] == {"type": "json_object"}
    assert (
        json.loads(payload["messages"][1]["content"])["project_context"]["project"]["name"]
        == "Test"
    )


def test_timeout_and_paid_model_fail_closed():
    requests = []

    def handler(request):
        requests.append(request)
        raise httpx.ReadTimeout("Private details", request=request)

    transport = httpx.MockTransport(handler)
    provider = OpenRouterProvider(provider_settings(), transport)
    with pytest.raises(DomainError) as error:
        asyncio.run(provider.advise(CoachMode.IDEA, "Help", {}))
    assert error.value.status == 504
    assert "Private" not in error.value.message
    count = len(requests)
    paid = OpenRouterProvider(
        Settings(openrouter_api_key="test", openrouter_model="paid/model"), transport
    )
    with pytest.raises(DomainError) as error:
        asyncio.run(paid.advise(CoachMode.IDEA, "Help", {}))
    assert error.value.code == "ai_model_not_free"
    assert len(requests) == count
