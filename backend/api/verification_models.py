"""Human decisions on actual requirement fulfillment."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from backend.api.lobby_models import LobbyModel, Version
from backend.api.result_models import Text, TextList
from backend.services.hako_public import PublicHakoError

Decision = Literal["confirmed", "not_fulfilled"]
VerificationState = Literal[
    "unplanned",
    "planned",
    "in_progress",
    "needs_review",
    "confirmed",
    "not_fulfilled",
]


class Proof(LobbyModel):
    task_id: UUID
    result_id: UUID
    result_version: Version
    criterion_id: UUID
    evidence_ids: Annotated[list[UUID], Field(min_length=1, max_length=50)]


class RequirementDecisionWrite(LobbyModel):
    revision_id: UUID
    expected_version: Version
    decision: Decision
    method: Text
    reason: Text
    proofs: Annotated[list[Proof], Field(max_length=100)] = Field(default_factory=list)
    limitations: TextList = Field(default_factory=list)


class RequirementDecision(RequirementDecisionWrite):
    id: UUID
    requirement_id: UUID
    project_id: UUID
    actor_id: UUID
    membership_id: UUID
    created_at: datetime
    version: Version
    current: bool


class RequirementVerification(LobbyModel):
    requirement_id: UUID
    revision_id: UUID
    description: str
    mandatory: bool
    state: VerificationState
    version: Version
    task_ids: list[UUID]
    decision_id: UUID | None


class RequirementVerificationPage(LobbyModel):
    revision_id: UUID | None
    items: list[RequirementVerification]


class HakoCriterionFinding(LobbyModel):
    criterion_id: UUID
    disposition: Literal["consistent", "insufficient", "contradiction", "uncertain"]
    analysis: Text
    evidence_ids: Annotated[list[UUID], Field(max_length=25)] = Field(default_factory=list)
    recommended_checks: TextList = Field(default_factory=list)


class HakoResultReview(LobbyModel):
    task_id: UUID
    result_id: UUID
    result_version: Version
    findings: Annotated[list[HakoCriterionFinding], Field(min_length=1, max_length=12)]
    assumptions: TextList = Field(default_factory=list)
    improvements: TextList = Field(default_factory=list)
    limitations: TextList = Field(default_factory=list)


class CriticalHumanReview(LobbyModel):
    proposal_id: UUID | None = None
    addressed_findings: Annotated[dict[UUID, Text], Field(max_length=12)] = Field(
        default_factory=dict
    )
    manual_reason: Text | None = None
    limitations: Annotated[list[Text], Field(min_length=1, max_length=25)]


class CriticalDecisionWrite(CriticalHumanReview):
    expected_version: Version


class PublicCriticalDecision(CriticalHumanReview):
    ai_state: Literal["completed", "invalid", "unavailable"]
    ai_error_code: PublicHakoError | None = None
    independent_ai_review: bool
    independent_human_review: bool


class CriticalDecisionView(LobbyModel):
    id: UUID
    actor_id: UUID
    created_at: datetime
    decision: PublicCriticalDecision


class CriticalReviewState(LobbyModel):
    state: Literal[
        "not_requested", "pending", "completed", "invalid", "stale", "unavailable", "canceled"
    ]
    job_id: UUID | None = None
    proposal_id: UUID | None = None
    error_code: PublicHakoError | None = None
    result: HakoResultReview | None = None
    human_decision: CriticalDecisionView | None = None


class MilestoneTaskInput(LobbyModel):
    task_id: UUID
    task_version: Version
    result_id: UUID
    result_version: Version


class PointCheck(LobbyModel):
    item: Text
    method: Text
    proof: Proof


class MilestoneWrite(LobbyModel):
    expected_version: Version
    plan_id: UUID
    reason: Text
    tasks: Annotated[list[MilestoneTaskInput], Field(min_length=1, max_length=100)]
    criteria: Annotated[list[PointCheck], Field(min_length=1, max_length=12)]
    artifacts: Annotated[list[PointCheck], Field(min_length=1, max_length=12)]
    requirement_versions: Annotated[dict[UUID, Version], Field(max_length=100)] = Field(
        default_factory=dict
    )
    requirement_decisions: Annotated[
        dict[UUID, RequirementDecisionWrite], Field(max_length=100)
    ] = Field(default_factory=dict)
    integration_run_ids: Annotated[list[UUID], Field(max_length=50)] = Field(default_factory=list)
    limitations: TextList = Field(default_factory=list)


class MilestoneDecision(LobbyModel):
    id: UUID
    milestone_id: UUID
    project_id: UUID
    plan_id: UUID
    version: Version
    actor_id: UUID
    membership_id: UUID
    created_at: datetime
    current: bool
    verification: MilestoneWrite


class MilestoneVerification(LobbyModel):
    integration_scope: Literal["intermediate", "final"] | None = None
    id: UUID
    plan_id: UUID
    version: Version
    state: Literal["waiting", "ready_for_review", "confirmed", "needs_review"]
    blockers: list[str]
    required_task_ids: list[UUID]
    requirement_ids: list[UUID]
    readiness_criteria: list[str]
    expected_artifacts: list[str]
    verification_rules: str
