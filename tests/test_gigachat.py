"""Offline tests for GigaChat integration."""

import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from backend.ai.client import AIClientError, GigaChatClient
from backend.ai.provider import GigaChatProvider
from backend.api.models import CoachAdvice, CoachMode
from backend.config import Settings
from backend.main import create_app
from backend.services.errors import DomainError


@pytest.mark.parametrize("mode", list(CoachMode))
def test_all_modes(mode):
    client = AsyncMock()
    client.generate_structured.return_value = CoachAdvice(summary="Test")
    provider = GigaChatProvider(Settings(gigachat_free_quota_confirmed=True), client)
    result = asyncio.run(provider.advise(mode, "Question", {"project": "SprintMind"}))
    assert isinstance(result, CoachAdvice)
    assert result.summary == "Test"
    kwargs = client.generate_structured.call_args.kwargs
    assert kwargs["response_schema"] is CoachAdvice
    assert json.loads(kwargs["user_prompt"])["project_context"]["project"] == "SprintMind"


def test_startup_without_key(monkeypatch, tmp_path):
    monkeypatch.setenv("GIGACHAT_CREDENTIALS", "")
    app = create_app(Settings(database_path=str(tmp_path / "test.sqlite3")))
    assert isinstance(app.state.coach.provider, GigaChatProvider)


def test_missing_key(monkeypatch):
    monkeypatch.setenv("GIGACHAT_CREDENTIALS", "")
    provider = GigaChatProvider(Settings(gigachat_free_quota_confirmed=True))
    with pytest.raises(DomainError) as error:
        asyncio.run(provider.advise(CoachMode.IDEA, "Question", {}))
    assert error.value.code == "ai_not_configured"


def test_disabled_quota():
    client = AsyncMock()
    provider = GigaChatProvider(Settings(), client)
    with pytest.raises(DomainError):
        asyncio.run(provider.advise(CoachMode.IDEA, "Question", {}))
    client.generate_structured.assert_not_called()


def test_invalid_json(monkeypatch):
    monkeypatch.setenv("GIGACHAT_CREDENTIALS", "test-placeholder")
    client = GigaChatClient()
    monkeypatch.setattr(client, "generate_text", AsyncMock(return_value="private invalid JSON"))
    with pytest.raises(AIClientError) as error:
        asyncio.run(client.generate_structured("system", "user", CoachAdvice))
    assert error.value.code == "ai_invalid_response"
    assert "private invalid JSON" not in str(error.value)


@pytest.mark.parametrize("status,code", [(429, "ai_rate_limited"), (504, "ai_timeout"), (503, "ai_unavailable")])
def test_provider_errors(status, code):
    client = AsyncMock()
    client.generate_structured.side_effect = AIClientError("Safe error", status, code)
    provider = GigaChatProvider(Settings(gigachat_free_quota_confirmed=True), client)
    with pytest.raises(DomainError) as error:
        asyncio.run(provider.advise(CoachMode.IDEA, "Question", {}))
    assert error.value.status == status
    assert error.value.code == code
