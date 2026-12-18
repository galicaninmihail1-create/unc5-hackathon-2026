"""R-05 regression coverage for public Hako reads and preserved internal accounting."""

import asyncio
import json
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest
from test_auth import browser, register
from test_cases import manual
from test_execution import materialize
from test_hako import Fake, enabled, first_job, run, start
from test_lobby import joined
from test_memberships import create
from test_planning import enabled as planning_enabled
from test_results import move, verdict, write
from test_sync import feed, snapshot, watch
from test_verification import critical_plan, prepare, require

from backend.services.errors import DomainError
from backend.services.hako_worker import Worker

PRIVATE_MARKER = "synthetic-provider-trace-48871"
INTERNAL_FIELDS = {
    "input",
    "attempts",
    "max_attempts",
    "next_attempt_at",
    "prompt_tokens",
    "completion_tokens",
    "total_tokens",
    "reserved_tokens",
    "budget_threshold",
    "provider",
    "model",
    "instruction_version",
    "skill_revisions",
    "fingerprint",
    "lease_until",
    "attempt_token",
    "snapshot",
}


def assert_safe(value):
    if isinstance(value, dict):
        assert not value.keys() & INTERNAL_FIELDS
        for item in value.values():
            assert_safe(item)
    elif isinstance(value, list):
        for item in value:
            assert_safe(item)
    elif isinstance(value, str):
        assert PRIVATE_MARKER not in value


def test_historical_jobs_proposals_events_and_notifications_for_project_roles(settings):
    app, _ = enabled(settings, hako_model=PRIVATE_MARKER)
    with browser(app) as lead, browser(app) as member, browser(app) as mentor:
        register(lead, "lead")
        register(member, "member")
        register(mentor, "mentor")
        path = create(lead)
        joined(lead, member, path)
        joined(lead, mentor, path, "mentor")
        cursors = [snapshot(c, path)["cursor"] for c in (lead, member, mentor)]

        case = manual(lead, path)
        requested = require(start(lead, path, case), 202)
        assert requested["state"] == "queued" and requested["error_code"] is None
        jobs = app.state.hako_jobs
        claimed = jobs.claim()
        assert claimed[0] == requested["id"]
        assert first_job(lead, path)["state"] == "running"
        asyncio.run(Worker.for_local_provider(jobs, Fake()).run(*claimed))
        job = first_job(lead, path)
        assert job["state"] == "succeeded"
        proposal_id = job["proposal_id"]
        with jobs.database.transaction(write=True) as repo:
            conn = repo.connection
            old_provenance, result = conn.execute(
                "SELECT provenance, result FROM ai_proposals WHERE id=?", (proposal_id,)
            ).fetchone()
            assert json.loads(old_provenance)["versions"]["model"] == PRIVATE_MARKER
            result = json.loads(result) | {"provider": {"model": PRIVATE_MARKER}}
            conn.execute(
                "UPDATE ai_proposals SET notices=?, result=? WHERE id=?",
                (
                    json.dumps(["human_review_required", "ai_budget_exhausted", PRIVATE_MARKER]),
                    json.dumps(result),
                    proposal_id,
                ),
            )
            assert conn.execute(
                "SELECT purpose, prompt_tokens, completion_tokens, total_tokens FROM ai_usage"
            ).fetchone() == ("generate", 31, 7, 38)
            assert conn.execute(
                "SELECT attempts, max_attempts FROM ai_jobs WHERE id=?", (job["id"],)
            ).fetchone() == (1, 3)

        failed_job = require(start(lead, path, case, "force", force=True), 202)
        assert run(
            Worker.for_local_provider(
                jobs, Fake(DomainError("ai_not_configured", PRIVATE_MARKER, 503))
            )
        )
        with jobs.database.transaction(write=True) as repo:
            conn = repo.connection
            conn.execute(
                "UPDATE ai_jobs SET error_code=? WHERE id=?",
                ("ai_budget_exhausted", failed_job["id"]),
            )
            conn.execute(
                "UPDATE notifications SET basis=? WHERE kind='hako_failed'",
                (json.dumps({"template": PRIVATE_MARKER, "budget_threshold": 48871}),),
            )

        assert mentor.get(path + "/jobs/" + failed_job["id"]).status_code == 404
        for client, cursor in zip((lead, member), cursors[:2], strict=True):
            failed = require(client.get(path + "/jobs/" + failed_job["id"]), 200)
            listing = require(client.get(path + "/jobs"), 200)
            assert failed == listing[0]
            assert failed["state"] == "failed" and failed["error_code"] == "ai_unavailable"
            assert failed["basis"]["case_version_id"] == case["id"]
            work = require(client.get(path + "/work-state"), 200)
            assert snapshot(client, path)["work"] == work
            events = feed(client, path, cursor)
            assert feed(client, path, cursor) == events
            inbox = watch(client, path)
            assert_safe([failed, listing, work, events, inbox])
            if client is mentor:
                assert not work["world"]["hako_activity"]
                assert client.get(path + "/proposals").status_code == 403
            else:
                assert work["world"]["hako_activity"][0]["state"] == "unavailable"
                assert any(row["kind"] == "hako_failed" for row in events["events"])
                proposal = require(client.get(path + "/proposals/" + proposal_id), 200)
                assert require(client.get(path + "/proposals"), 200)[0] == proposal
                assert proposal["provenance"]["source"] == "hako"
                assert proposal["provenance"]["case_version_id"] == case["id"]
                assert proposal["result"]["items"][0]["source"]["quote"]
                assert proposal["notices"] == ["human_review_required"]
                assert_safe(proposal)
        assert any(row["kind"] == "hako_failed" for row in watch(lead, path)["items"])
        assert require(start(lead, path, case, "force", force=True), 202)["id"] == failed_job["id"]
        assert start(member, path, case, "member").status_code == 403


def test_legacy_critical_decision_hides_execution_diagnostics(settings):
    app, _ = planning_enabled(replace(settings, hako_daily_requests=0))
    with browser(app) as lead, browser(app) as reviewer:
        register(lead, "lead")
        user = register(reviewer, "reviewer").json()
        path, _, (task, _) = materialize(
            lead, member=reviewer, change=critical_plan(lead, user["id"])
        )
        url, result, criterion, material = prepare(lead, path, task)
        endpoint = result + "/critical-review"
        job = require(write(lead, endpoint, "start", expected_version=5), 202)
        assert job["basis"]["result_id"] == result.rsplit("/", 1)[-1]
        assert run(Worker.for_local_provider(app.state.hako_jobs, Fake()))
        verdict(
            reviewer,
            result,
            5,
            criterion,
            evidence=[material],
            verification_kind="documented_check",
        ).raise_for_status()
        resolution = {"manual_reason": "Manual verification", "limitations": ["Local only"]}
        assert (
            move(reviewer, url, "complete", 6, result, critical_review=resolution).status_code
            == 200
        )
        with app.state.hako_jobs.database.transaction(write=True) as repo:
            conn = repo.connection
            raw = json.loads(
                conn.execute("SELECT decision FROM critical_review_decisions").fetchone()[0]
            )
            assert raw["ai_error_code"] == "ai_budget_exhausted" and raw["snapshot"]
            raw.update(snapshot=PRIVATE_MARKER, diagnostics={"model": PRIVATE_MARKER})
            conn.execute("UPDATE critical_review_decisions SET decision=?", (json.dumps(raw),))
        state = require(reviewer.get(endpoint), 200)
        signed = state["human_decision"]["decision"]
        assert signed["ai_error_code"] == "ai_unavailable"
        assert signed["manual_reason"] == resolution["manual_reason"]
        assert signed["independent_human_review"] is True
        assert_safe(state)


def test_capacity_http_error_and_safe_openapi(settings):
    app, _ = enabled(settings, hako_queue_limit=1)
    with browser(app) as lead:
        register(lead, "lead")
        first, second = create(lead), create(lead, "Other")
        manual(lead, first)
        case = manual(lead, second)
        overloaded = start(lead, second, case)
        assert require(overloaded, 503) == {
            "error": {
                "code": "ai_unavailable",
                "message": "Интеллектуальная помощь сейчас недоступна.",
            }
        }
        assert "Retry-After" not in overloaded.headers
        schema = require(lead.get("/openapi.json"), 200)
    docs = Path(__file__).resolve().parents[1] / "docs"
    baseline = json.loads((docs / "OPENAPI_BE-009.2D.json").read_text(encoding="utf-8"))
    for path, operations in baseline["paths"].items():
        assert schema["paths"][path] == operations, path
    # Own projects can omit dates. Keep every other historical response field exact.
    calendar_fields = {
        "BoardCard": {"deadline"},
        "PlannedTask": {"deadline", "planned_end", "planned_start"},
        "TaskDetail": {"deadline", "planned_end", "planned_start"},
    }
    result_report_additive = {
        "goal",
        "decisions",
        "compatibility",
        "branch_or_revision",
        "next_actions",
    }
    for name, model in baseline["components"]["schemas"].items():
        current = schema["components"]["schemas"][name]
        if name in {"ResultReport", "ResultWrite"}:
            for extra in result_report_additive:
                current["properties"].pop(extra, None)
        for field in calendar_fields.get(name, set()):
            property_schema = current["properties"][field]
            variants = property_schema.pop("anyOf")
            assert len(variants) == 2 and {"type": "null"} in variants
            property_schema.update(
                next(variant for variant in variants if variant != {"type": "null"})
            )
        assert current == model, name
    historical = json.loads((docs / "OPENAPI_BE-009.1B.1.json").read_text(encoding="utf-8"))
    models = schema["components"]["schemas"]
    for name in (
        "JobView",
        "JobBasis",
        "ProposalProvenance",
        "HakoActivity",
        "PublicCriticalDecision",
    ):
        assert not models[name]["properties"].keys() & INTERNAL_FIELDS
        assert models[name] == historical["components"]["schemas"][name]
    operation = schema["paths"]["/api/v1/projects/{project_id}/case/analysis"]["post"]
    assert "429" not in operation["responses"] and "503" in operation["responses"]
    assert not any(
        code in json.dumps(schema)
        for code in ("ai_budget_exhausted", "ai_queue_full", "ai_rate_limited", PRIVATE_MARKER)
    )


@pytest.mark.parametrize("final_state", ["canceled", "stale", "failed"])
def test_distinct_public_terminal_states(settings, final_state):
    app, _ = enabled(settings)
    with browser(app) as lead:
        register(lead, "lead")
        path = create(lead)
        manual(lead, path)
        first = first_job(lead, path)
        if final_state == "canceled":
            lead.post(path + "/jobs/" + first["id"] + "/cancel").raise_for_status()
        elif final_state == "stale":
            manual(lead, path, "New case", 1)
        else:
            assert run(Worker.for_local_provider(app.state.hako_jobs, Fake("invalid", "invalid")))
        current = require(lead.get(path + "/jobs/" + first["id"]), 200)
        assert current["state"] == final_state
        assert (
            current["error_code"]
            == {"canceled": None, "stale": "context_changed", "failed": "ai_response_invalid"}[
                final_state
            ]
        )


def test_legacy_coach_history_projects_saved_artifact(settings):
    app, _ = enabled(settings)
    with browser(app) as lead:
        register(lead, "lead")
        path = create(lead)
        project = path.rsplit("/", 1)[-1]
        with app.state.hako_jobs.database.transaction(write=True) as repo:
            repo.save(
                "coach_replies",
                {
                    "id": str(uuid4()),
                    "project_id": project,
                    "mode": "idea",
                    "message": "What is the problem?",
                    "created_at": "2026-12-10T12:00:00+00:00",
                    "model": PRIVATE_MARKER,
                    "advice": {
                        "summary": "Check the problem statement.",
                        "prompt_tokens": 48871,
                        "draft": {"problem": "A real project problem", "provider": PRIVATE_MARKER},
                    },
                },
            )
        replies = require(lead.get(path + "/coach"), 200)
        assert replies[0]["advice"]["draft"] == {"problem": "A real project problem"}
        assert_safe(replies)
