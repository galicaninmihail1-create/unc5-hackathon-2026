"""Allowlisted projection of Hako execution and provenance metadata."""

from typing import Literal

PublicHakoError = Literal[
    "ai_unavailable",
    "ai_failed",
    "ai_response_invalid",
    "ai_context_unavailable",
    "ai_format_unavailable",
    "context_changed",
]
UNAVAILABLE = frozenset(
    {
        "ai_budget_exhausted",
        "ai_queue_full",
        "ai_disabled",
        "ai_not_configured",
        "ai_unavailable",
        "ai_rate_limited",
        "ai_timeout",
        "ai_connect_failed",
        "ai_preflight_timeout",
    }
)
UNAVAILABLE_MESSAGE = "Интеллектуальная помощь сейчас недоступна."
_PROJECT_BASIS_FIELDS = (
    "case_version",
    "draft_version",
    "approved_version",
    "requirements_id",
    "requirements_version",
    "preliminary_roles_id",
    "selection_id",
    "refined_roles_id",
    "passport_id",
    "passport_version",
    "target_version",
    "task_id",
    "result_id",
    "result_version",
)
_PROJECT_NOTICES = frozenset(
    {
        "human_review_required",
        "unreadable_pages",
        "feasibility_not_verified",
        "estimates_unverified",
        "mandatory_uncovered",
    }
)


def public_error(code: str | None) -> PublicHakoError | None:
    if code is None:
        return None
    if code in UNAVAILABLE:
        return "ai_unavailable"
    if code in {"context_changed", "authority_changed"}:
        return "context_changed"
    if code == "ai_context_too_large":
        return "ai_context_unavailable"
    if code == "ai_response_invalid":
        return "ai_response_invalid"
    if code == "ai_format_unavailable":
        return "ai_format_unavailable"
    return "ai_failed"


def public_basis(case_id: str, stored_input: dict) -> dict:
    return {"case_version_id": case_id} | {
        key: stored_input[key] for key in _PROJECT_BASIS_FIELDS if key in stored_input
    }


def public_notices(stored_notices: list) -> list[str]:
    return [note for note in stored_notices if isinstance(note, str) and note in _PROJECT_NOTICES]
