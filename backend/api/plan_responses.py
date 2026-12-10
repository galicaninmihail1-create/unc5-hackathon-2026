"""Public planning diagnostics and immutable revision views."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from backend.api.coverage_models import EvaluatedGap
from backend.api.lobby_models import EventDetails, Version
from backend.api.plan_models import Horizon, Milestone, PlanContent, PlannedTask, TaskImpact
from backend.services.hako_public import PublicHakoError


class DiagnosticRef(BaseModel):
    task_id: str | None = None
    reservation_index: int | None = None


class Diagnostic(DiagnosticRef):
    code: str
    task_ids: list[str] | None = None
    dependency_id: str | None = None
    milestone_id: str | None = None
    requirement_id: UUID | None = None
    membership_id: UUID | None = None
    overlaps_with: DiagnosticRef | None = None
    kind: str | None = None


class Edge(BaseModel):
    from_: str = Field(alias="from")
    to: str


class CPMTiming(BaseModel):
    early_start: int
    early_finish: int
    late_start: int
    late_finish: int
    float_minutes: int


class Graph(BaseModel):
    status: Literal["computed", "empty", "missing_estimates", "invalid_graph"]
    topological_order: list[str]
    edges: list[Edge]
    duration_minutes: int | None
    timing: dict[str, CPMTiming]
    critical_task_ids: list[str]
    critical_edges: list[Edge]
    missing_estimate_task_ids: list[str]


class DeadlineBound(BaseModel):
    kind: Literal["horizon", "task_deadline", "milestone", "dependent_task"]
    at: datetime
    ref: str


class CalendarTiming(BaseModel):
    horizon: Horizon
    horizon_deadline: datetime | None
    latest_start_at: datetime | None
    latest_finish_at: datetime | None
    bounds: list[DeadlineBound]
    unresolved_successor_ids: list[str]
    missing_estimate: bool


class Calendar(BaseModel):
    earliest_work_at: datetime | None
    submission_deadline: datetime | None
    defense_at: datetime | None
    timing: dict[str, CalendarTiming]


class WorkInterval(BaseModel):
    start: datetime
    end: datetime
    kind: Literal["task", "reservation"]
    ref: str


class Workload(BaseModel):
    membership_id: UUID
    availability: Literal["declared", "empty", "unknown"]
    available_minutes: float | None
    remaining_available_minutes: float | None = None
    estimated_minutes: int | None
    known_estimated_minutes: int
    missing_estimate_task_ids: list[str]
    reserved_minutes: float
    scheduled_minutes: float
    remaining_minutes: float | None
    overload_minutes: float | None
    intervals: list[WorkInterval]


class RequirementCoverage(BaseModel):
    requirement_id: UUID
    mandatory: bool
    status: Literal["planned", "unplanned"]
    verification_status: Literal["unverified"] | None = None
    task_ids: list[str]
    optional_task_ids: list[str]
    milestone_ids: list[str]


class PlanValidation(BaseModel):
    status: Literal["valid", "invalid"]
    errors: list[Diagnostic]
    warnings: list[Diagnostic]
    graph: Graph
    calendar: Calendar | None = None
    partial: bool | None = None
    coverage_gaps: list[EvaluatedGap] | None = None
    schedule_feasible: bool
    schedule_status: Literal["feasible", "infeasible", "uncertain"] | None = None
    workload: list[Workload]
    coverage: list[RequirementCoverage]


class PlanBasis(BaseModel):
    case_version_id: UUID
    case_version: int
    requirements_id: UUID
    requirements_version: int
    team_confirmation_id: UUID
    lobby_version: int
    authority_revision: UUID | None
    preliminary_roles_id: UUID
    selection_id: UUID
    refined_roles_id: UUID
    passport_id: UUID
    passport_version: int
    event: EventDetails
    mentor_reviewer_ids: list[UUID]
    skill_revisions: dict[UUID, str]


class PlanVersionSummary(BaseModel):
    id: UUID
    project_id: UUID
    passport_id: UUID
    version: int
    state: Literal["draft", "approved"]
    draft_id: UUID | None
    author_id: UUID
    created_at: datetime
    reason: str
    basis: PlanBasis
    risk_reason: str | None
    source: Literal["manual", "hako"]


class PlanVersion(PlanVersionSummary):
    data: PlanContent
    validation: PlanValidation


class Changes(BaseModel):
    added: list[str]
    removed: list[str]
    changed: dict[str, list[str]]


class Comparison(BaseModel):
    base_version_id: UUID
    target_version_id: UUID
    tasks: Changes
    milestones: Changes
    reservations_changed: bool
    basis_changed: bool


class PlanVersionDetail(PlanVersion):
    comparison: Comparison | None = None


class WorkingMilestone(Milestone):
    id: UUID
    task_ids: list[UUID]
    verification_state: Literal["waiting", "ready_for_review", "confirmed", "needs_review"]
    verification_version: Version


class Generation(BaseModel):
    state: Literal["not_requested", "queued", "running", "succeeded", "failed", "canceled", "stale"]
    job_id: UUID | None
    proposal_id: UUID | None = None
    error_code: PublicHakoError | None = None


class PlanImpact(BaseModel):
    needs_review: bool
    reasons: list[str]
    affected_task_ids: list[UUID]
    unknown_task_ids: list[UUID]
    unaffected_task_ids: list[UUID]
    tasks: dict[UUID, TaskImpact]


class PlanSnapshot(BaseModel):
    ready_for_planning: bool
    passport_id: UUID | None
    candidate_case_version_id: UUID | None
    effective_case_version_id: UUID | None
    draft: PlanVersion | None
    approved: PlanVersion | None
    validation_status: Literal["valid", "invalid", "stale", "not_validated"]
    generation: Generation
    needs_review: bool
    impact: PlanImpact | None
    ready_for_execution: bool
    task_count: int
    tasks: list[PlannedTask]
    milestones: list[WorkingMilestone]
    validation: PlanValidation | None


class DiagnosticView(BaseModel):
    version_id: UUID | None
    needs_review: bool
    schedule_feasible: bool | None


class GraphView(DiagnosticView):
    graph: Graph | None
    calendar: Calendar | None = None


class WorkloadView(DiagnosticView):
    workload: list[Workload] | None
