"""Contracts shared by the planning API and Hako response validator."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StringConstraints

from backend.api.coverage_models import AcceptedGapIDs, CoverageGaps
from backend.api.execution_models import PlanTaskStatus, TaskExecution, TaskHistoryEntry
from backend.api.lobby_models import Availability, Instant, LobbyModel, Version
from backend.api.result_models import Criterion, ResultSummary

Text = Annotated[str, StringConstraints(min_length=1, max_length=2000)]
Title = Annotated[str, StringConstraints(min_length=1, max_length=200)]
Texts = Annotated[list[Text], Field(min_length=1, max_length=12)]
LocalID = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")]
Phase = Literal[
    "team_assembly",
    "research",
    "concept",
    "planning",
    "development",
    "testing",
    "defense",
    "closure",
]
Priority = Literal["critical", "high", "medium", "low"]
ReservationKind = Literal["integration", "testing", "submission", "demo_preparation", "contingency"]
Horizon = Literal["submission", "defense", "both"]
Intervals = Annotated[list[Availability], Field(max_length=20)]
RequirementIDs = Annotated[list[UUID], Field(max_length=100)]


class PlanTask(LobbyModel):
    local_id: LocalID
    title: Title
    description: Text
    goal: Text
    direction: Title
    phase: Phase
    stage: Title | None = None
    priority: Priority = "medium"
    integration: bool = False
    required: Annotated[bool, Field(strict=True)] = True
    assignee_membership_id: UUID
    additional_assignee_membership_ids: Annotated[list[UUID], Field(max_length=49)] = Field(
        default_factory=list
    )
    estimate_minutes: Annotated[int, Field(strict=True, gt=0, le=525600)] | None = None
    autonomous_wait_minutes: Annotated[int, Field(strict=True, ge=0, le=525600)] | None = None
    horizon: Horizon | None = None
    planned_start: Instant | None = None
    planned_end: Instant | None = None
    work_intervals: Intervals = Field(default_factory=list)
    deadline: Instant | None = None
    depends_on: Annotated[list[LocalID], Field(max_length=100)] = Field(default_factory=list)
    expected_result: Text
    acceptance_criteria: Texts
    requirement_ids: RequirementIDs = Field(default_factory=list)
    optional_reason: Text | None = None
    verification_method: Text
    confirmation_policy: Literal["self", "evidence", "criteria", "reviewer", "milestone"]
    reviewer_membership_id: UUID | None = None
    review_limitation: Text | None = None
    checklist: Annotated[list[Text], Field(max_length=20)] = Field(default_factory=list)
    milestone_id: LocalID | None = None


class Milestone(LobbyModel):
    local_id: LocalID
    title: Title
    phase: Phase
    goal: Text
    requirement_ids: RequirementIDs = Field(default_factory=list)
    readiness_criteria: Texts
    expected_artifacts: Texts
    verification_rules: Text
    requires_integration_evidence: bool = False
    integration_scope: Literal["intermediate", "final"] | None = None
    due_at: Instant
    horizon: Horizon | None = None


class Reservation(LobbyModel):
    kind: ReservationKind
    membership_id: UUID
    window: Availability
    horizon: Horizon | None = None
    reason: Text


class PlanContent(LobbyModel):
    tasks: Annotated[list[PlanTask], Field(max_length=100)]
    milestones: Annotated[list[Milestone], Field(max_length=30)] = Field(default_factory=list)
    reservations: Annotated[list[Reservation], Field(max_length=60)] = Field(default_factory=list)
    coverage_gaps: CoverageGaps = Field(default_factory=list)
    demo_not_applicable_reason: Text | None = None


class DraftWrite(LobbyModel):
    expected_version: Version
    passport_id: UUID
    reason: Text
    plan: PlanContent


class ExpectedVersion(LobbyModel):
    expected_version: Version


class ApprovePlan(ExpectedVersion):
    reason: Text
    accepted_risk_reason: Text | None = None
    accepted_gap_ids: AcceptedGapIDs = Field(default_factory=list)


class ImpactReason(LobbyModel):
    code: str
    requirement_ids: list[UUID] = Field(default_factory=list)
    dependency_id: UUID | None = None


class TaskImpact(LobbyModel):
    status: Literal["affected", "unknown", "unaffected"]
    reasons: list[ImpactReason]


class PlannedTask(PlanTask):
    id: UUID
    project_id: UUID
    plan_id: UUID
    status: PlanTaskStatus
    assignee_membership_id: UUID | None
    assignment_version: Version
    needs_assignment: bool
    estimate_minutes: int | None
    planned_start: datetime | None
    planned_end: datetime | None
    deadline: datetime | None
    depends_on: list[UUID]
    unmet_dependency_ids: list[UUID]
    milestone_id: UUID | None
    version: Version
    created_at: datetime
    updated_at: datetime
    history: list[TaskHistoryEntry]
    execution: TaskExecution
    ended_additional_assignee_membership_ids: list[UUID]
    impact: TaskImpact
    criteria: list[Criterion]
    result: ResultSummary | None = None
