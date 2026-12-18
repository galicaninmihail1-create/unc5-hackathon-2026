import asyncio

import pytest
from conftest import authenticated_client
from test_auth import browser, register
from test_cases import manual
from test_coach import record_fake_advice
from test_hako import Fake, enabled, first_job, run, start
from test_memberships import create

from backend.api.models import CoachAdvice
from backend.config import Settings
from backend.main import create_app
from backend.services.errors import DomainError
from backend.services.hako_worker import Worker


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

    app = create_app(settings)
    with authenticated_client(app) as client:
        project = client.post("/api/v1/projects", json={"name": "Проверка"}).json()
        root = f"/api/v1/projects/{project['id']}"
        artifact = root + "/artifacts/research_plan"
        original = {"hypotheses": [confirmed, rejected, pending]}
        saved = client.put(artifact, json={"data": original, "expected_version": 0}).json()
        reply = record_fake_advice(app, project["id"], Provider(), "research_plan", "Дополни")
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
    "failure,expected",
    [
        (DomainError("ai_rate_limited", "Private provider detail", 429), "ai_unavailable"),
        (DomainError("ai_timeout", "Private provider detail", 504), "ai_unavailable"),
        (DomainError("ai_unavailable", "Private provider detail", 503), "ai_unavailable"),
        ("partial malformed data", "ai_response_invalid"),
    ],
)
def test_generation_failure_does_not_save_partial_advice(settings, failure, expected):
    app, _ = enabled(settings, hako_max_attempts=1)
    with browser(app) as lead:
        register(lead, "lead")
        path = create(lead)
        case = manual(lead, path)
        start(lead, path, case).raise_for_status()
        assert run(Worker.for_local_provider(app.state.hako_jobs, Fake(failure, failure)))
        result = first_job(lead, path)
        assert result["state"] == "failed"
        assert result["error_code"] == expected
        proposals = lead.get(path + "/proposals").json()
        assert all(proposal["result"] is None for proposal in proposals)
        assert "Private provider detail" not in str(result) + str(proposals)
        assert lead.get(path + "/coach").json() == []


def test_provider_enforces_overall_deadline(settings):
    app, _ = enabled(settings, ai_timeout_seconds=0.01)

    class Slow:
        async def analyze_case(self, context, repair):
            await asyncio.sleep(0.1)
            raise AssertionError("Model timeout was not enforced")

    with browser(app) as lead:
        register(lead, "lead")
        path = create(lead)
        case = manual(lead, path)
        start(lead, path, case).raise_for_status()
        assert run(Worker.for_local_provider(app.state.hako_jobs, Slow()))
        assert first_job(lead, path)["error_code"] == "ai_unavailable"
