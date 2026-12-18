"""AUD-010 isolated structured-JSON normalization tests for all 6 Hako operations + dialogue."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from backend.ai.case_analysis import AnalysisReply, InvalidAnalysis, validate_analysis
from backend.ai.hako_dialogue import validate_dialogue
from backend.ai.json_normalize import decode_structured_json, normalize_structured_json
from backend.ai.launch_analysis import validate_launch

CASE_TEXT = "Deliver a working README."
NOW = datetime(2026, 12, 12, 10, 0, tzinfo=UTC)


def _wrap_variants(payload: dict) -> list[tuple[str, str]]:
    raw = json.dumps(payload, ensure_ascii=False)
    return [
        ("plain", raw),
        ("bom_plain", "\ufeff  " + raw + "\n"),
        ("fence_json", f"```json\n{raw}\n```"),
        ("fence_JSON_bom", f"\ufeff```JSON\r\n{raw}\r\n```\n"),
        ("fence_bare", f"```\n{raw}\n```"),
    ]


@pytest.mark.parametrize(
    ("name", "raw"),
    [
        ("prose_before_fence", 'Here is JSON:\n```json\n{"ok": true}\n```'),
        ("prose_after_fence", '```json\n{"ok": true}\n```\nDone.'),
        ("unclosed_fence", '```json\n{"ok": true}'),
        ("two_fences", '```json\n{"a": 1}\n```\n```json\n{"b": 2}\n```'),
        ("duplicate_key", '{"a": 1, "a": 2}'),
        ("nan_value", '{"a": NaN}'),
        ("infinity_value", '{"a": Infinity}'),
        ("empty_fence", "```json\n\n```"),
        ("plain_prose", "Just an explanation without JSON."),
    ],
)
def test_aud010_rejects_unsafe_or_malformed_wrappers(name: str, raw: str) -> None:
    with pytest.raises(ValueError):
        decode_structured_json(raw)


def test_aud010_case_analysis_accepts_full_fences_and_bom() -> None:
    project = str(uuid4())
    case = {
        "id": str(uuid4()),
        "project_id": project,
        "extraction_status": "ready",
        "text": CASE_TEXT,
        "segments": [{"kind": "text", "index": 1, "start": 0, "end": len(CASE_TEXT)}],
        "unreadable_pages": [],
    }
    payload = {
        "summary": "Case summary",
        "goals": ["Ship README"],
        "audience": None,
        "competencies": ["Backend"],
        "risks": [],
        "recommendations": [],
        "items": [
            {
                "description": "Deliver a working README",
                "category": "deliverable",
                "origin": "organizer",
                "mandatory": True,
                "source": {"quote": CASE_TEXT, "start": 0, "end": len(CASE_TEXT)},
                "weight": None,
                "points": None,
            }
        ],
    }
    for label, text in _wrap_variants(payload):
        data, notices = validate_analysis(AnalysisReply(text), case, project)
        assert data["summary"] == "Case summary", label
        assert "human_review_required" in notices
    with pytest.raises(InvalidAnalysis, match="invalid_json"):
        validate_analysis(
            AnalysisReply("Note:\n```json\n" + json.dumps(payload) + "\n```"),
            case,
            project,
        )


def _base_launch_context(operation: str) -> tuple[dict, str, str, str]:
    member_id = str(uuid4())
    req_id = str(uuid4())
    req_rev_id = str(uuid4())
    event = {
        "team_name": "TeamA",
        "event_name": "Hack",
        "expected_participants": 1,
        "starts_at": (NOW + timedelta(minutes=10)).isoformat(),
        "submission_deadline": (NOW + timedelta(hours=4)).isoformat(),
        "defense_at": (NOW + timedelta(hours=5)).isoformat(),
        "timezone": "UTC",
        "constraints": "",
        "post_submission_preparation": "allowed",
    }
    people = {
        member_id: {
            "hackathon_experience": "intermediate",
            "technical_level": "intermediate",
            "ai_experience": "beginner",
            "preferred_directions": ["backend"],
            "availability": [
                {
                    "start": (NOW + timedelta(minutes=10)).isoformat(),
                    "end": (NOW + timedelta(hours=4)).isoformat(),
                }
            ],
        }
    }
    reqs = {
        req_id: {
            "id": req_id,
            "description": "Deliver README",
            "category": "deliverable",
            "origin": "organizer",
            "mandatory": True,
        }
    }
    ctx = {
        "people": people,
        "requirements": reqs,
        "event": event,
        "requirements_revision_id": req_rev_id,
        "as_of": NOW,
        "own": False,
        "operation": operation,
        "mentor_reviewer_ids": frozenset(),
    }
    return ctx, member_id, req_id, req_rev_id


@pytest.mark.parametrize("operation", ["role_suggestion", "role_refinement"])
def test_aud010_role_operations_accept_fenced_json(operation: str) -> None:
    ctx, member_id, req_id, _ = _base_launch_context(operation)
    payload = {
        "assignments": [
            {
                "membership_id": member_id,
                "primary": "Backend",
                "responsibilities": ["Build API"],
                "deliverables": ["README"],
                "requirement_ids": [req_id],
                "rationale": "Matches skills",
                "evidence_fields": ["preferred_directions"],
            }
        ],
        "gaps": [],
    }
    for label, text in _wrap_variants(payload):
        data, _ = validate_launch(AnalysisReply(text), ctx)
        assert data["assignments"][0]["membership_id"] == member_id, label


def test_aud010_concept_generation_accepts_fenced_json() -> None:
    ctx, _, req_id, _ = _base_launch_context("concept_generation")
    payload = {
        "concepts": [
            {
                "name": "DirectApp",
                "idea": "Simple tool",
                "problem": "Manual work",
                "audience": "Teams",
                "solution": "CLI + API",
                "value": "Fast delivery",
                "scenario": "Run locally",
                "mvp": [
                    {"name": "Core", "requirement_ids": [req_id], "verification": "Check README"}
                ],
                "coverage": [
                    {"requirement_id": req_id, "approach": "Write README", "verification": "Read"}
                ],
                "complexity": "low",
                "time_rationale": "Fits window",
                "critique": "Minimal scope",
            }
        ],
        "limited_alternatives_reason": "Single viable path within constraints",
    }
    for label, text in _wrap_variants(payload):
        data, _ = validate_launch(AnalysisReply(text), ctx)
        assert data["concepts"][0]["name"] == "DirectApp", label


def test_aud010_plan_generation_accepts_fenced_json() -> None:
    ctx, member_id, req_id, _ = _base_launch_context("plan_generation")
    t0 = (NOW + timedelta(minutes=20)).isoformat()
    t1 = (NOW + timedelta(minutes=50)).isoformat()
    res_windows = [
        (
            kind,
            (NOW + timedelta(minutes=60 + idx * 15)).isoformat(),
            (NOW + timedelta(minutes=75 + idx * 15)).isoformat(),
        )
        for idx, kind in enumerate(
            ("integration", "testing", "submission", "demo_preparation", "contingency")
        )
    ]
    payload = {
        "tasks": [
            {
                "local_id": "T1",
                "title": "Write README",
                "description": "Create README",
                "goal": "Meet deliverable",
                "direction": "Backend",
                "phase": "development",
                "assignee_membership_id": member_id,
                "estimate_minutes": 30,
                "work_intervals": [{"start": t0, "end": t1}],
                "deadline": t1,
                "depends_on": [],
                "expected_result": "README.md",
                "acceptance_criteria": ["File exists"],
                "requirement_ids": [req_id],
                "verification_method": "Manual check",
                "confirmation_policy": "self",
                "priority": "medium",
            }
        ],
        "milestones": [],
        "reservations": [
            {
                "kind": kind,
                "membership_id": member_id,
                "window": {"start": start, "end": end},
                "reason": kind,
            }
            for kind, start, end in res_windows
        ],
    }
    for label, text in _wrap_variants(payload):
        data, _ = validate_launch(AnalysisReply(text), ctx)
        assert data["plan"]["tasks"][0]["local_id"] == "T1", label


def test_aud010_result_review_accepts_fenced_json() -> None:
    task_id, rev_id, crit_id, ev_id = (str(uuid4()) for _ in range(4))
    ctx = {
        "operation": "result_review",
        "task_id": task_id,
        "result_id": rev_id,
        "result_version": 1,
        "criteria": [{"id": crit_id, "text": "Tests pass"}],
        "materials": [{"id": ev_id, "criterion_id": crit_id, "text_excerpt": "447 passed"}],
    }
    payload = {
        "task_id": task_id,
        "result_id": rev_id,
        "result_version": 1,
        "findings": [
            {
                "criterion_id": crit_id,
                "disposition": "consistent",
                "analysis": "Matches log excerpt",
                "evidence_ids": [ev_id],
                "recommended_checks": ["Confirm locally"],
            }
        ],
        "assumptions": [],
        "limitations": ["Excerpt only"],
        "improvements": [],
    }
    for label, text in _wrap_variants(payload):
        data, _ = validate_launch(AnalysisReply(text), ctx)
        assert data["task_id"] == task_id, label


def test_aud010_dialogue_accepts_fenced_json_and_rejects_prose() -> None:
    payload = {"body": "Проверьте логи миграции.", "memory": None}
    for label, text in _wrap_variants(payload):
        data, _ = validate_dialogue(AnalysisReply(text))
        assert data["body"] == "Проверьте логи миграции.", label
    with pytest.raises(InvalidAnalysis, match="invalid_json"):
        validate_dialogue(AnalysisReply("Ответ:\n```json\n" + json.dumps(payload) + "\n```"))
    assert normalize_structured_json("\ufeff```json\n{}\n```") == "{}"
