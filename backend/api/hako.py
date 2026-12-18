"""Hako polling and teamlead review endpoints."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from backend.api.auth import CurrentUser, project_membership, require_csrf, team_chat_access
from backend.api.case_models import CaseModel, RequirementInput, Version
from backend.api.coverage_models import EvaluatedGap
from backend.api.launch_models import Concept, ConceptsProposal, RolesContent
from backend.api.models import ErrorResponse
from backend.api.plan_models import PlanContent
from backend.api.plan_responses import Diagnostic, PlanValidation
from backend.api.verification_models import HakoResultReview
from backend.services.hako_jobs import JobService
from backend.services.hako_proposals import ProposalService
from backend.services.hako_public import UNAVAILABLE_MESSAGE, PublicHakoError

router = APIRouter(
    prefix="/projects/{project_id}",
    dependencies=[Depends(require_csrf), Depends(project_membership)],
    tags=["hako"],
)
Key = Annotated[str, Header(alias="Idempotency-Key", pattern=r"^[A-Za-z0-9._:-]{1,100}$")]
Limit = Annotated[int, Query(ge=1, le=50)]
Offset = Annotated[int, Query(ge=0, le=2**31 - 1)]


class Start(CaseModel):
    case_version_id: UUID
    force: bool = False


class Accept(CaseModel):
    expected_version: Version
    replace_draft: bool = False


class Reject(CaseModel):
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class JobBasis(CaseModel):
    case_version_id: UUID
    case_version: int | None = None
    draft_version: int | None = None
    approved_version: int | None = None
    requirements_id: UUID | None = None
    requirements_version: int | None = None
    preliminary_roles_id: UUID | None = None
    selection_id: UUID | None = None
    refined_roles_id: UUID | None = None
    passport_id: UUID | None = None
    passport_version: int | None = None
    target_version: int | None = None
    task_id: UUID | None = None
    result_id: UUID | None = None
    result_version: int | None = None


class JobView(CaseModel):
    id: UUID
    project_id: UUID
    actor_id: UUID
    case_version_id: UUID
    operation: Literal[
        "case_analysis",
        "role_suggestion",
        "concept_generation",
        "role_refinement",
        "plan_generation",
        "result_review",
    ]
    state: Literal["queued", "running", "succeeded", "failed", "canceled", "stale"]
    error_code: PublicHakoError | None
    proposal_id: UUID | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    basis: JobBasis


class ProposalProvenance(JobBasis):
    source: Literal["hako"]


class ProposalMetadata(CaseModel):
    id: UUID
    project_id: UUID
    job_id: UUID
    validation_status: Literal["valid", "invalid"]
    review_status: Literal["pending", "accepted", "rejected"]
    stale: bool
    notices: list[str]
    provenance: ProposalProvenance
    created_at: datetime
    reviewer_id: UUID | None
    reviewed_at: datetime | None
    review_reason: str | None
    applied_revision_id: UUID | None
    applied_launch_id: UUID | None
    applied_plan_id: UUID | None


class PlanProposalResult(CaseModel):
    plan: PlanContent
    validation: PlanValidation


class PlanProposal(ProposalMetadata):
    type: Literal["plan_generation"]
    result: PlanProposalResult | None


class CaseProposalResult(BaseModel):
    summary: str
    goals: list[str]
    audience: str | None
    competencies: list[str]
    risks: list[str]
    recommendations: list[str]
    items: list[RequirementInput]


class CaseProposal(ProposalMetadata):
    type: Literal["case_analysis"]
    result: CaseProposalResult | None


class RoleSignal(BaseModel):
    membership_id: UUID
    undeclared_skills: list[str]
    availability: Literal["unknown", "none", "declared"]
    potential_overload: bool
    preference_alignment: bool | None
    profile_missing: bool


class RoleDiagnostics(BaseModel):
    member_signals: list[RoleSignal]
    unassigned_members: list[UUID]
    uncovered_mandatory: list[UUID]


class RoleProposalResult(RolesContent):
    model_config = ConfigDict(extra="ignore")
    diagnostics: RoleDiagnostics


class RoleProposal(ProposalMetadata):
    type: Literal["role_suggestion", "role_refinement"]
    result: RoleProposalResult | None


class ConceptComparison(BaseModel):
    declared_coverage: list[UUID]
    missing_mandatory: list[UUID]
    partial: bool
    coverage_gaps: list[EvaluatedGap]
    coverage_errors: list[Diagnostic]
    undeclared_competencies: list[str]
    complexity_estimate: Literal["low", "medium", "high", "unknown"]
    time_rationale: str
    team_members_with_declared_windows: int
    team_members_without_windows: int
    submission_deadline: datetime | None
    unknowns: list[str]
    risks: list[str]
    critique: str


class ComparedConcept(Concept):
    model_config = ConfigDict(extra="ignore")
    comparison: ConceptComparison


class ConceptProposalResult(ConceptsProposal):
    model_config = ConfigDict(extra="ignore")
    concepts: Annotated[list[ComparedConcept], Field(min_length=1, max_length=3)]


class ConceptProposal(ProposalMetadata):
    type: Literal["concept_generation"]
    result: ConceptProposalResult | None


class CriticalProposal(ProposalMetadata):
    type: Literal["result_review"]
    result: HakoResultReview | None


Proposal = Annotated[
    PlanProposal | CaseProposal | RoleProposal | ConceptProposal | CriticalProposal,
    Field(discriminator="type"),
]
JOB_UNAVAILABLE_RESPONSE = {
    503: {
        "model": ErrorResponse,
        "description": "Интеллектуальная помощь временно недоступна",
        "content": {
            "application/json": {
                "example": {"error": {"code": "ai_unavailable", "message": UNAVAILABLE_MESSAGE}}
            }
        },
    }
}
PROPOSAL_ERRORS = {code: {"model": ErrorResponse} for code in (401, 403, 404, 409, 422, 503)}


def jobs(request: Request) -> JobService:
    return request.app.state.hako_jobs


def proposals(request: Request) -> ProposalService:
    return request.app.state.hako_proposals


Jobs = Annotated[JobService, Depends(jobs)]
Proposals = Annotated[ProposalService, Depends(proposals)]


@router.post(
    "/case/analysis",
    status_code=202,
    response_model=JobView,
    response_model_exclude_unset=True,
    responses=JOB_UNAVAILABLE_RESPONSE,
)
def start_analysis(
    project_id: str, body: Start, user: CurrentUser, key: Key, service: Jobs
) -> dict:
    return service.request(project_id, user.id, str(body.case_version_id), key, body.force)


@router.get("/jobs", response_model=list[JobView], response_model_exclude_unset=True)
def list_jobs(project_id: str, service: Jobs, limit: Limit = 30, offset: Offset = 0) -> list:
    return service.list(project_id, limit, offset)


@router.get("/jobs/{job_id}", response_model=JobView, response_model_exclude_unset=True)
def get_job(project_id: str, job_id: str, service: Jobs) -> dict:
    return service.get(project_id, job_id)


@router.post("/jobs/{job_id}/cancel", response_model=JobView, response_model_exclude_unset=True)
def cancel_job(project_id: str, job_id: str, service: Jobs) -> dict:
    return service.cancel(project_id, job_id)


@router.get(
    "/proposals",
    dependencies=[Depends(team_chat_access)],
    response_model=list[Proposal],
    response_model_exclude_unset=True,
    responses=PROPOSAL_ERRORS,
)
def list_proposals(
    project_id: str,
    service: Proposals,
    limit: Limit = 30,
    offset: Offset = 0,
) -> list:
    return service.list(project_id, limit, offset)


@router.get(
    "/proposals/{proposal_id}",
    dependencies=[Depends(team_chat_access)],
    response_model=Proposal,
    response_model_exclude_unset=True,
    responses=PROPOSAL_ERRORS,
)
def get_proposal(project_id: str, proposal_id: str, service: Proposals) -> dict:
    return service.get(project_id, proposal_id)


@router.post(
    "/proposals/{proposal_id}/accept",
    response_model=Proposal,
    response_model_exclude_unset=True,
    responses=PROPOSAL_ERRORS,
)
def accept_proposal(
    project_id: str,
    proposal_id: str,
    body: Accept,
    user: CurrentUser,
    key: Key,
    service: Proposals,
) -> dict:
    return service.review(
        project_id, proposal_id, user.id, key, "accepted", body.model_dump(exclude_defaults=True)
    )


@router.post(
    "/proposals/{proposal_id}/reject",
    response_model=Proposal,
    response_model_exclude_unset=True,
    responses=PROPOSAL_ERRORS,
)
def reject_proposal(
    project_id: str,
    proposal_id: str,
    body: Reject,
    user: CurrentUser,
    key: Key,
    service: Proposals,
) -> dict:
    return service.review(project_id, proposal_id, user.id, key, "rejected", body.model_dump())
