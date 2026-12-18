"""Compact read contracts for the working project."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from backend.api.execution_models import ActionAvailability, PlanTaskStatus, WorkflowStatus
from backend.api.lobby_models import AvatarProfile, LobbyModel
from backend.api.plan_models import Horizon, Phase, Priority
from backend.services.hako_public import PublicHakoError

ChapterState = Literal[
    "unavailable",
    "available",
    "in_progress",
    "waiting_review",
    "completed",
    "needs_review",
    "blocked",
    "not_applicable",
]
PointState = Literal["waiting", "ready_for_review", "confirmed", "needs_review"]
RequirementState = Literal[
    "unplanned",
    "planned",
    "in_progress",
    "needs_review",
    "confirmed",
    "not_fulfilled",
]


class BoardFilter(LobbyModel):
    phase: Phase | None = None
    status: PlanTaskStatus | None = None
    priority: Priority | None = None
    membership_id: UUID | None = None
    mine: bool = False
    focus_task_id: UUID | None = None


class BoardBlocker(LobbyModel):
    id: UUID
    kind: str
    source: Literal["server", "manual"]
    related_task_id: UUID | None


class BoardCard(LobbyModel):
    id: UUID
    version: int
    title: str
    priority: Priority
    required: bool
    integration: bool
    phase: Phase
    horizon: Horizon | None
    assignee_membership_id: UUID | None
    additional_assignee_membership_ids: list[UUID]
    reviewer_membership_id: UUID | None
    deadline: datetime | None
    depends_on: list[UUID]
    milestone_id: UUID | None
    status: PlanTaskStatus
    work_status: WorkflowStatus
    result_state: Literal["absent", "pending", "current", "needs_review"]
    blockers: list[BoardBlocker]
    actions: dict[str, ActionAvailability]


class Kanban(LobbyModel):
    columns: dict[PlanTaskStatus, list[UUID]]
    cards: list[BoardCard]


class Chapter(LobbyModel):
    id: Phase
    label_key: str
    order: int
    state: ChapterState
    accessible: bool
    task_ids: list[UUID]
    active_membership_ids: list[UUID]
    milestone_ids: list[UUID]
    required_task_count: int
    confirmed_required_task_count: int
    satisfied: list[str]
    pending: list[str]
    limitations: list[str]


class WorkPoint(LobbyModel):
    id: UUID
    title: str
    version: int
    phase: Phase
    state: PointState
    integration_scope: Literal["intermediate", "final"] | None
    task_ids: list[UUID]
    blockers: list[str]


class WorkBasis(LobbyModel):
    lobby_version: int
    team_confirmation: Literal["unconfirmed", "confirmed", "needs_review"]
    expected_participants: int | None
    active_participants: int
    missing_event_fields: list[str]
    case_status: str
    case_version_id: UUID | None
    effective_case_version_id: UUID | None
    requirements_revision_id: UUID | None
    preliminary_roles_id: UUID | None
    selected_concept_id: UUID | None
    refined_roles_id: UUID | None
    passport_id: UUID | None
    ready_for_planning: bool
    plan_id: UUID | None
    plan_version: int | None
    plan_needs_review: bool
    starts_at: datetime | None
    submission_deadline: datetime | None
    defense_at: datetime | None
    post_submission_preparation: Literal["allowed", "forbidden", "unknown"] | None


class PublishedFocus(LobbyModel):
    membership_id: UUID
    task_id: UUID | None
    version: int
    updated_at: datetime | None
    actor_id: UUID | None


class TaskRecommendation(LobbyModel):
    task_id: UUID
    reason: Literal["priority_deadline_assignment"] = "priority_deadline_assignment"


class ParticipantFocus(LobbyModel):
    membership_id: UUID
    display_name: str
    system_role: Literal["teamlead", "member", "mentor"]
    avatar: AvatarProfile
    primary_role: str | None
    additional_roles: list[str]
    primary_task_id: UUID | None
    focus_source: Literal["selected", "published", "single_active", "none"]
    published_focus: PublishedFocus
    next_task: TaskRecommendation | None
    placement: Literal["active_task", "active_tasks", "milestone", "lobby", "waiting"]
    placement_reason: str
    last_confirmed_milestone_id: UUID | None
    assigned_task_ids: list[UUID]
    working_task_ids: list[UUID]
    available_task_ids: list[UUID]
    blocked_task_ids: list[UUID]
    submitted_task_ids: list[UUID]
    review_queue_task_ids: list[UUID]
    confirmed_task_ids: list[UUID]
    reviewed_task_ids: list[UUID]


class WorkEvent(LobbyModel):
    kind: str
    occurred_at: datetime


class HakoActivity(LobbyModel):
    operation: str
    job_id: UUID
    state: Literal[
        "queued",
        "running",
        "succeeded",
        "needs_review",
        "failed",
        "unavailable",
        "canceled",
        "stale",
    ]
    error_code: PublicHakoError | None


class World(LobbyModel):
    participants: list[ParticipantFocus]
    active_chapter_ids: list[Phase]
    available_chapter_ids: list[Phase]
    team_focus_chapter_ids: list[Phase]
    primary_team_focus_chapter_id: Phase | None
    team_focus_source: Literal["active_work", "available_chapter", "none"]
    hako_availability: Literal["available", "unavailable", "restricted"]
    hako_activity: list[HakoActivity]
    recent_events: list[WorkEvent]


class Indicator(LobbyModel):
    numerator: int
    denominator: int
    percent: float | None
    basis_state: Literal["defined", "missing", "empty", "not_applicable"]
    reason: str | None


class TaskIndicator(Indicator):
    id: Literal["task_completion"] = "task_completion"
    task_count: int
    status_counts: dict[PlanTaskStatus, int]
    confirmed_count: int
    stale_done_count: int
    required_count: int
    optional_count: int
    excluded_deferred_count: int
    excluded_canceled_count: int
    plan_id: UUID | None


class RequirementIndicator(Indicator):
    id: Literal["mandatory_requirements"] = "mandatory_requirements"
    revision_id: UUID | None
    state_counts: dict[RequirementState, int]


class CriticalIndicator(Indicator):
    id: Literal["critical_readiness"] = "critical_readiness"
    required_task_ids: list[UUID]
    required_milestone_ids: list[UUID]
    confirmed_task_ids: list[UUID]
    confirmed_milestone_ids: list[UUID]


class DefenseItem(LobbyModel):
    id: str
    required: bool
    state: Literal["confirmed", "pending", "unknown", "not_applicable"]


class DefenseIndicator(Indicator):
    id: Literal["defense_readiness"] = "defense_readiness"
    checklist_basis: Literal["event_default"] | None
    items: list[DefenseItem]


class WorkProgress(LobbyModel):
    task_completion: TaskIndicator
    mandatory_requirements: RequirementIndicator
    critical_readiness: CriticalIndicator
    defense_readiness: DefenseIndicator


class ProjectReadiness(LobbyModel):
    state: Literal["not_defined", "in_progress", "needs_review", "ready"]
    required_milestones: int
    confirmed_milestones: int
    mandatory_requirements: int
    confirmed_requirements: int


class WorkState(LobbyModel):
    project_id: UUID
    scope: Literal["team", "assigned_reviews"]
    basis: WorkBasis
    chapters: list[Chapter]
    kanban: Kanban
    milestones: list[WorkPoint]
    world: World
    progress: WorkProgress | None
    project_readiness: ProjectReadiness | None
