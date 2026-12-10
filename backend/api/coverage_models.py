"""Coverage gaps are proposals until a versioned human decision accepts them."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from backend.api.lobby_models import Instant, LobbyModel, Version

GapText = Annotated[str, Field(min_length=1, max_length=1000)]


class CoverageGap(LobbyModel):
    requirement_id: UUID
    requirement_revision_id: UUID
    reason: GapText
    consequence: GapText
    recovery_action: GapText


CoverageGaps = Annotated[list[CoverageGap], Field(max_length=100)]
AcceptedGapIDs = Annotated[list[UUID], Field(max_length=100)]


class GapAcceptance(LobbyModel):
    actor_id: UUID
    accepted_at: Instant
    draft_id: UUID
    draft_version: Version
    reason: Annotated[str, Field(min_length=1, max_length=2000)]


class EvaluatedGap(CoverageGap):
    acceptance_status: Literal["pending", "accepted"]
    acceptance: GapAcceptance | None = None
