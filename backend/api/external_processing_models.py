"""Inputs for human decisions about sending project material to a processor."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, JsonValue, StrictBool, model_validator

from backend.api.lobby_models import Instant, LobbyModel, Version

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


# Case analysis and a single original message keep their original, narrower scopes.
ProjectionOperation = Literal[
    "role_suggestion",
    "concept_generation",
    "role_refinement",
    "plan_generation",
    "result_review",
    "conversation",
]


class ExternalOperationChoice(ExternalProjectChoice):
    operation: ProjectionOperation
    materials_permitted: StrictBool

    @model_validator(mode="after")
    def confirm_rights(self):
        if self.allow and not self.materials_permitted:
            raise ValueError("Регламент и права на материалы должны разрешать обработку.")
        return self


class ExternalPurposeView(LobbyModel):
    operation: ProjectionOperation
    scope: Literal["operation_project", "operation_personal", "projection_source"]
    provider: Literal["gigachat"] = "gigachat"
    policy_version: int
    processing_enabled: Literal[False] = False
    information: str
    status: Literal["missing", "allowed", "refused", "stale"]
    version: int
    recorded_at: datetime | None


class ExternalProjectionWrite(ExternalConsentWrite):
    projection_version: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")] | None = None
    expires_at: Instant | None = None

    @model_validator(mode="after")
    def exact_grant(self):
        if self.allow and (not self.projection_version or self.expires_at is None):
            raise ValueError("Подтвердите выбранные материалы и срок разрешения.")
        return self


class ExternalProjectionView(ExternalPurposeView):
    job_id: UUID
    projection_version: str | None
    category: Literal["ordinary_project", "personal"] | None
    expires_at: datetime | None
    sections: list[str]
    own_material: dict[str, JsonValue]
