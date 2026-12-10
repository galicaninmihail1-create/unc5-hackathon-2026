"""Shared validation of partial coverage against the approved requirement set."""

from datetime import datetime
from uuid import UUID

from backend.api.coverage_models import CoverageGap
from backend.services.errors import DomainError


def assess_gaps(
    proposed: list[CoverageGap], missing: set[str], revision: str | None
) -> tuple[list[dict], list[dict]]:
    errors, gaps, seen = [], [], set()
    for gap in proposed:
        ref = str(gap.requirement_id)
        if ref in seen:
            errors.append({"code": "duplicate_coverage_gap", "requirement_id": ref})
        elif ref not in missing:
            errors.append({"code": "invalid_coverage_gap", "requirement_id": ref})
        elif str(gap.requirement_revision_id) != revision:
            errors.append({"code": "stale_coverage_gap", "requirement_id": ref})
        else:
            gaps.append(gap.model_dump(mode="json") | {"acceptance_status": "pending"})
        seen.add(ref)
    for ref in sorted(missing - {gap["requirement_id"] for gap in gaps}):
        errors.append({"code": "mandatory_uncovered", "requirement_id": ref})
    return gaps, errors


def accept_gaps(
    gaps: list[dict], accepted: list[UUID], draft: dict, actor: str, reason: str, at: datetime
) -> list[dict]:
    references = {str(ref) for ref in accepted}
    if len(references) != len(accepted) or references != {gap["requirement_id"] for gap in gaps}:
        raise DomainError(
            "coverage_acceptance_mismatch",
            "Подтвердите ровно те пропуски, которые зафиксированы в текущей диагностике.",
            422,
        )
    decision = {
        "actor_id": actor,
        "accepted_at": at.isoformat(),
        "draft_id": draft["id"],
        "draft_version": draft["version"],
        "reason": reason,
    }
    return [gap | {"acceptance_status": "accepted", "acceptance": decision} for gap in gaps]
