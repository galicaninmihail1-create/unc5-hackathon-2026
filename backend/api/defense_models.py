"""Readiness distinguishes participant claims from current verification."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from backend.api.lobby_models import LobbyModel

Text = Annotated[str, Field(min_length=1, max_length=1000)]


class DefenseRequirement(LobbyModel):
    requirement_id: UUID
    description: str
    mandatory: bool
    state: str
    decision_id: UUID | None


class DefenseResult(LobbyModel):
    task_id: UUID
    title: str
    result_id: UUID
    result_version: int
    basis: Literal["human_confirmed"] = "human_confirmed"


class DefenseSubmission(LobbyModel):
    expected_plan_id: UUID
    expected_requirements_revision_id: UUID
    expected_basis: str
    claimed_readiness: Literal["ready", "partial", "not_ready"]
    notes: Text


class DefenseDeliveryView(LobbyModel):
    submission_id: UUID
    submitted_at: datetime
    claimed_readiness: Literal["ready", "partial", "not_ready"]
    confirmed_readiness: Literal["confirmed", "unconfirmed"]
    notes: str


class DefenseView(LobbyModel):
    plan_id: UUID | None
    requirements_revision_id: UUID | None
    defense_at: datetime | None
    basis: str
    confirmed_readiness: Literal["confirmed", "unconfirmed"]
    requirements: list[DefenseRequirement]
    results: list[DefenseResult]
    submission: DefenseDeliveryView | None


class DefensePracticeWrite(LobbyModel):
    scope: Literal["private", "team"]
    expected_basis: str
    explicit_consent: Literal[True]


class DefensePrompt(LobbyModel):
    text: str
    requirement_id: UUID | None = None
    result_id: UUID | None = None


class DefensePracticeView(LobbyModel):
    session_id: UUID
    scope: Literal["private", "team"]
    status: Literal["ready", "stale"]
    basis: str
    prompts: list[DefensePrompt]


class ProjectOutcomeWrite(LobbyModel):
    expected_basis: str
    defense: Literal["not_recorded", "confirmed_by_user"]
    notes: Text


class EpilogueTask(LobbyModel):
    id: UUID
    title: str
    status: str
    version: int


class EpilogueView(LobbyModel):
    project_id: UUID
    state: Literal["working", "completed"]
    outcome_id: UUID | None
    completed_at: datetime | None
    archived_at: datetime | None = None
    archive_version: int = 0
    basis: str
    plan_id: UUID | None
    concept_id: UUID | None
    goals: list[str]
    submission: DefenseDeliveryView | None
    defense: Literal["not_recorded", "confirmed_by_user"]
    notes: str | None
    confirmed_readiness: Literal["confirmed", "unconfirmed"]
    requirements: list[DefenseRequirement]
    results: list[DefenseResult]
    tasks: list[EpilogueTask]


class ProjectArchiveWrite(LobbyModel):
    expected_archive_version: Annotated[int, Field(ge=0)]
