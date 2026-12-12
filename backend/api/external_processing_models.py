"""Inputs for human decisions about sending project material to a processor."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StrictBool

from backend.api.lobby_models import LobbyModel, Version

Category = Literal["ordinary_project"]
ConsentScope = Literal["personal", "case_source"]
PolicyReason = Annotated[str, Field(min_length=1, max_length=1000)]


class ExternalPolicyDescription(LobbyModel):
    provider: Literal["gigachat"] = "gigachat"
    policy_version: int
    category: Category = "ordinary_project"
    processing_enabled: Literal[False] = False
    information: str


class ExternalConsentWrite(LobbyModel):
    expected_version: Version
    policy_version: Version
    allow: StrictBool


class ExternalProjectChoice(ExternalConsentWrite):
    reason: PolicyReason


class ExternalConsentView(LobbyModel):
    scope: Literal[
        "personal",
        "project",
        "case_source",
        "dialogue_personal",
        "dialogue_project",
        "message_source",
    ]
    source_id: UUID | None
    status: Literal["missing", "allowed", "refused", "stale"]
    version: int
    policy_version: int
    recorded_at: datetime | None
