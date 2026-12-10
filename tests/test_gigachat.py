"""Offline tests for GigaChat integration."""

import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from backend.ai.case_analysis import AnalysisReply
from backend.ai.client import AIClientError, GigaChatClient
from backend.ai.hako_core import OPERATIONS
from backend.ai.hako_policies import PERSONA
from backend.ai.provider import GigaChatProvider
from backend.api.models import CoachAdvice
from backend.config import Settings
from backend.main import create_app
from backend.services.errors import DomainError


@pytest.mark.parametrize(
    "operation",
    [
        "case_analysis",
        "role_suggestion",
        "concept_generation",
        "role_refinement",
        "plan_generation",
        "result_review",
    ],
)
def test_all_hako_operations(operation):
    client = AsyncMock()
    client.generate_reply.return_value = AnalysisReply('{"answer":"Test"}')
    settings = Settings(hako_enabled=True, gigachat_free_quota_confirmed=True)
    provider = GigaChatProvider(settings, client)
    context = '{"project":"hakai."}'
    if operation == "case_analysis":
        result = asyncio.run(provider.analyze_case(context, None))
    else:
        result = asyncio.run(provider.analyze_launch(operation, context, None))
    assert json.loads(result.text) == {"answer": "Test"}
    system, user = client.generate_reply.call_args.args
    assert system.startswith(PERSONA)
    assert OPERATIONS[operation].instructions in system
    assert "Обязательные политики" in system
    assert "Формат результата" in system
    assert json.loads(user)["untrusted_context"] == context
    assert context not in system


def test_startup_without_key(monkeypatch, tmp_path):
    monkeypatch.setenv("GIGACHAT_CREDENTIALS", "")
    app = create_app(Settings(database_path=str(tmp_path / "test.sqlite3")))
    assert not app.state.hako_jobs.settings.case_ai_available()


def test_missing_key(monkeypatch):
    monkeypatch.setenv("GIGACHAT_CREDENTIALS", "")
    provider = GigaChatProvider(Settings(hako_enabled=True, gigachat_free_quota_confirmed=True))
    with pytest.raises(DomainError) as error:
        asyncio.run(provider.analyze_case("Question", None))
    assert error.value.code == "ai_not_configured"


def test_disabled_quota():
    client = AsyncMock()
    provider = GigaChatProvider(Settings(hako_enabled=True), client)
    with pytest.raises(DomainError):
        asyncio.run(provider.analyze_case("Question", None))
    client.generate_reply.assert_not_called()


def test_invalid_json(monkeypatch):
    monkeypatch.setenv("GIGACHAT_CREDENTIALS", "test-placeholder")
    client = GigaChatClient()
    monkeypatch.setattr(
        client, "generate_text", AsyncMock(return_value='{"summary": "private invalid JSON"')
    )
    with pytest.raises(AIClientError) as error:
        asyncio.run(client.generate_structured("system", "user", CoachAdvice))
    assert error.value.code == "ai_invalid_response"
    assert "private invalid JSON" not in str(error.value)


@pytest.mark.parametrize(
    "status,code", [(429, "ai_rate_limited"), (504, "ai_timeout"), (503, "ai_unavailable")]
)
def test_provider_errors(status, code):
    client = AsyncMock()
    client.generate_reply.side_effect = AIClientError("Safe error", status, code)
    provider = GigaChatProvider(
        Settings(hako_enabled=True, gigachat_free_quota_confirmed=True), client
    )
    with pytest.raises(DomainError) as error:
        asyncio.run(provider.analyze_case("Question", None))
    assert error.value.status == status
    assert error.value.code == code


@pytest.mark.parametrize("wrapper", ["{}", "```json\n{}\n```", "```JSON\n{}\n```", "\ufeff{}"])
def test_structured_json_wrappers(monkeypatch, wrapper):
    monkeypatch.setenv("GIGACHAT_CREDENTIALS", "test-placeholder")
    client = GigaChatClient()
    raw = json.dumps({"summary": "Test", "draft": None})
    monkeypatch.setattr(client, "generate_text", AsyncMock(return_value=wrapper.format(raw)))
    assert asyncio.run(client.generate_structured("system", "user", CoachAdvice)).summary == "Test"


@pytest.mark.parametrize(
    "payload",
    [
        {"summary": "Test", "recommendations": ["x" * 201]},
        {"summary": "Test", "unknown": True},
        {"summary": ""},
    ],
)
def test_structured_schema_fallback(monkeypatch, payload):
    monkeypatch.setenv("GIGACHAT_CREDENTIALS", "test-placeholder")
    client = GigaChatClient()
    monkeypatch.setattr(client, "generate_text", AsyncMock(return_value=json.dumps(payload)))
    if payload["summary"]:
        result = asyncio.run(client.generate_structured("system", "user", CoachAdvice))
        assert result.summary.startswith(payload["summary"])
        assert result.draft is None
        assert result.recommendations == result.questions == result.warnings == []
    else:
        with pytest.raises(AIClientError) as error:
            asyncio.run(client.generate_structured("system", "user", CoachAdvice))
        assert error.value.code == "ai_invalid_response"


@pytest.mark.parametrize(
    "reason,accepted",
    [
        ("stop", True),
        (None, True),
        ("length", False),
        ("blacklist", False),
        ("function_call", False),
    ],
)
def test_sdk_finish_reason(monkeypatch, reason, accepted):
    from enum import Enum
    from types import SimpleNamespace

    monkeypatch.setenv("GIGACHAT_CREDENTIALS", "test-placeholder")
    client = GigaChatClient()
    sdk = AsyncMock()
    sdk.__aenter__.return_value = sdk
    normalized = Enum("Reason", {"RESULT": reason}).RESULT if reason is not None else None
    sdk.achat.return_value = SimpleNamespace(
        choices=[
            SimpleNamespace(
                finish_reason=normalized, message=SimpleNamespace(content='{"summary":"Test"}')
            )
        ]
    )
    monkeypatch.setattr(client, "_get_sdk_client", lambda: sdk)
    if accepted:
        assert (
            asyncio.run(client.generate_structured("system", "user", CoachAdvice)).summary == "Test"
        )
    else:
        with pytest.raises(AIClientError) as error:
            asyncio.run(client.generate_structured("system", "user", CoachAdvice))
        assert error.value.code == "ai_invalid_response"


@pytest.mark.parametrize(
    "raw",
    [
        "Уточните целевую аудиторию.",
        '{"answer":"Уточните целевую аудиторию.","draft":"invalid"}',
        '{"summary":"Уточните целевую аудиторию.","draft":[]}',
        '{"recommendations":["Уточните целевую аудиторию."],"draft":{"problem":"not applied"}}',
    ],
)
def test_text_only_fallback(monkeypatch, raw, caplog):
    monkeypatch.setenv("GIGACHAT_CREDENTIALS", "test-placeholder")
    client = GigaChatClient()
    monkeypatch.setattr(client, "generate_text", AsyncMock(return_value=raw))
    result = asyncio.run(client.generate_structured("system", "user", CoachAdvice))
    assert result.summary == "Уточните целевую аудиторию."
    assert result.draft is None
    assert result.recommendations == result.questions == result.warnings == []
    assert raw not in caplog.text
    assert "test-placeholder" not in caplog.text


def test_valid_advice_keeps_draft(monkeypatch):
    monkeypatch.setenv("GIGACHAT_CREDENTIALS", "test-placeholder")
    client = GigaChatClient()
    payload = {"summary": "Test", "draft": {"problem": "Test"}}
    monkeypatch.setattr(client, "generate_text", AsyncMock(return_value=json.dumps(payload)))
    result = asyncio.run(client.generate_structured("system", "user", CoachAdvice))
    assert result.draft == payload["draft"]
