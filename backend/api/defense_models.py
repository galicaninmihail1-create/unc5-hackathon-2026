"""Readiness distinguishes participant claims from current verification."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, field_validator, model_validator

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


class DefenseDeadline(LobbyModel):
    at: datetime | None
    seconds_remaining: Annotated[int, Field(ge=0)] | None


class DefenseBlocker(LobbyModel):
    task_id: UUID
    task_version: int


class ReviewEvidence(LobbyModel):
    open_critical_task_ids: list[UUID]
    unassigned_task_ids: list[UUID]
    resource_blocked_task_ids: list[UUID]
    missing_integration_milestone_ids: list[UUID]
    verified_run_ids: list[UUID]
    main_scenario_ids: list[UUID]
    architecture_revision_ids: list[UUID]
    artifact_revision_ids: list[UUID]
    route_revision: int
    remaining_reserve_minutes: dict[str, int] | None
    post_submission_preparation: Literal["allowed", "forbidden", "unknown"]
    manual_checks: list[str]


class DefenseAuditView(LobbyModel):
    evidence: ReviewEvidence | None = None
    basis: str
    submission: DefenseDeadline
    defense: DefenseDeadline
    confirmed_readiness: Literal["confirmed", "unconfirmed"]
    critical_blockers: list[DefenseBlocker]
    unconfirmed_mandatory_requirements: list[UUID]
    checks: list[
        Literal[
            "confirm_plan",
            "resolve_critical_blockers",
            "collect_mandatory_evidence",
            "reproduce_demo_and_attach_evidence",
            "check_current_plan_and_requirements",
        ]
    ]
    suggested_priority: Literal["none", "stabilize_demo", "offer_voluntary_practice"]


class DefensePracticeWrite(LobbyModel):
    scope: Literal["private", "team"]
    expected_basis: str
    explicit_consent: Literal[True]

    @field_validator("explicit_consent", mode="before")
    @classmethod
    def explicit(cls, value):
        if value is not True:
            raise ValueError("Требуется явное согласие на тренировку.")
        return value


class DefensePrompt(LobbyModel):
    text: str
    source_kind: Literal["concept", "technical", "task"] | None = None
    source_id: UUID | None = None
    requirement_id: UUID | None = None
    result_id: UUID | None = None


class DefensePackageTask(LobbyModel):
    id: UUID
    title: str
    expected_result: str
    status: str
    version: int


class DefenseBrief(LobbyModel):
    case_version_id: UUID | None = None
    concept: dict | None = None
    responsibility: dict | None = None
    decisions: list[dict] = Field(default_factory=list)
    evidence: list[dict] = Field(default_factory=list)
    architecture: list[dict] = Field(default_factory=list)
    constraints: dict = Field(default_factory=dict)
    assignments: list[dict] = Field(default_factory=list)


PresentationMode = Literal["each", "single", "several"]


class DefenseFormatWrite(LobbyModel):
    expected_basis: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    format: PresentationMode
    speaker_ids: Annotated[list[UUID], Field(min_length=1, max_length=50)]
    duration_minutes: Annotated[int, Field(gt=0, strict=True)] | None = None
    instructions: Text | None = None

    @model_validator(mode="after")
    def speakers(self):
        size = len(self.speaker_ids)
        if (
            len(set(self.speaker_ids)) != size
            or (self.format == "single" and size != 1)
            or (self.format == "several" and size < 2)
        ):
            raise ValueError("Уточните состав выступающих.")
        return self


class AgreedFormat(LobbyModel):
    status: Literal["unknown", "needs_review", "agreed"]
    decision_id: UUID | None
    format: PresentationMode | None
    speaker_ids: list[UUID]
    duration_minutes: int | None
    instructions: str | None


class SpeakerCandidate(LobbyModel):
    member_id: UUID
    assigned_task_ids: list[UUID]
    confirmed_result_ids: list[UUID]


class PresentationView(LobbyModel):
    selection: AgreedFormat
    basis: str | None
    candidates: list[SpeakerCandidate]
    allowed_actions: list[Literal["propose"]]
    active_question_id: UUID | None


class DefensePackageView(LobbyModel):
    presentation: AgreedFormat | None = None
    speaker: bool | None = None
    brief: DefenseBrief | None = None
    scope: Literal["private", "team"]
    plan_id: UUID
    requirements_revision_id: UUID | None
    submission_deadline: datetime | None
    defense_at: datetime | None
    basis: str
    confirmed_readiness: Literal["confirmed", "unconfirmed"]
    tasks: list[DefensePackageTask]
    requirements: list[DefenseRequirement]
    results: list[DefenseResult]
    practice_prompts: list[DefensePrompt]


class DefensePracticeView(LobbyModel):
    session_id: UUID
    scope: Literal["private", "team"]
    status: Literal["ready", "stale"]
    basis: str
    prompts: list[DefensePrompt]
    phase: Literal["awaiting_answer", "reviewing", "finished", "stale"] = "awaiting_answer"
    turn: int = 0
    question_index: int | None = None
    clarification: bool = False
    last_feedback_id: UUID | None = None


class ProjectOutcomeWrite(LobbyModel):
    expected_basis: str
    defense: Literal["not_recorded", "confirmed_by_user"]
    notes: Text


class EpilogueTask(LobbyModel):
    id: UUID
    title: str
    status: str
    version: int


class EpilogueConcept(LobbyModel):
    id: UUID
    name: str
    idea: str


class EpilogueRouteChange(LobbyModel):
    task_id: UUID
    task_version: int
    at: datetime
    kind: Literal[
        "calendar_replanned", "deferred", "canceled", "restored", "responsibility_changed"
    ]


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
    concept: EpilogueConcept | None = None
    goals: list[str]
    route_changes: list[EpilogueRouteChange] = Field(default_factory=list)
    unresolved_blocker_task_ids: list[UUID] = Field(default_factory=list)
    submission: DefenseDeliveryView | None
    defense: Literal["not_recorded", "confirmed_by_user"]
    notes: str | None
    confirmed_readiness: Literal["confirmed", "unconfirmed"]
    requirements: list[DefenseRequirement]
    results: list[DefenseResult]
    tasks: list[EpilogueTask]


class ProjectArchiveWrite(LobbyModel):
    expected_archive_version: Annotated[int, Field(ge=0)]
