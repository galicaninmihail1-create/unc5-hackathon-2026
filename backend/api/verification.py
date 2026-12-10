"""Project routes for requirement fulfillment decisions."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request

from backend.api.auth import CookieToken, CurrentUser, require_csrf
from backend.api.hako import Key, Limit, Offset
from backend.api.planning import ERRORS, require_project_member
from backend.api.verification_models import (
    MilestoneDecision,
    MilestoneVerification,
    MilestoneWrite,
    RequirementDecision,
    RequirementDecisionWrite,
    RequirementVerificationPage,
)
from backend.services.milestone_verification import MilestoneVerificationService
from backend.services.verification import VerificationService

router = APIRouter(
    prefix="/projects/{project_id}/requirements",
    dependencies=[Depends(require_csrf), Depends(require_project_member)],
    responses=ERRORS,
    tags=["verification"],
)


def verification(request: Request) -> VerificationService:
    return request.app.state.verification


Verification = Annotated[VerificationService, Depends(verification)]


@router.get("/verification", response_model=RequirementVerificationPage)
def summary(
    project_id: str,
    user: CurrentUser,
    service: Verification,
    limit: Limit = 30,
    offset: Offset = 0,
) -> dict:
    return service.summary(project_id, user.id, limit, offset)


@router.get("/{requirement_id}/confirmations", response_model=list[RequirementDecision])
def history(
    project_id: str,
    requirement_id: UUID,
    user: CurrentUser,
    service: Verification,
    limit: Limit = 30,
    offset: Offset = 0,
) -> list:
    return service.history(project_id, user.id, str(requirement_id), limit, offset)


@router.post("/{requirement_id}/confirmations", response_model=RequirementDecision, status_code=201)
def decide(
    project_id: str,
    requirement_id: UUID,
    user: CurrentUser,
    service: Verification,
    body: RequirementDecisionWrite,
    key: Key,
    token: CookieToken,
) -> dict:
    return service.decide(project_id, user.id, str(requirement_id), body, key, token)


milestones = APIRouter(
    prefix="/projects/{project_id}/plan/milestones/{milestone_id}",
    dependencies=[Depends(require_csrf), Depends(require_project_member)],
    responses=ERRORS,
    tags=["verification"],
)


def milestones_service(request: Request) -> MilestoneVerificationService:
    return request.app.state.milestone_verification


Milestones = Annotated[MilestoneVerificationService, Depends(milestones_service)]


@milestones.get("", response_model=MilestoneVerification)
def milestone(project_id: str, milestone_id: UUID, user: CurrentUser, service: Milestones) -> dict:
    return service.state(project_id, user.id, str(milestone_id))


@milestones.get("/confirmations", response_model=list[MilestoneDecision])
def milestone_history(
    project_id: str,
    milestone_id: UUID,
    user: CurrentUser,
    service: Milestones,
    limit: Limit = 30,
    offset: Offset = 0,
) -> list:
    return service.history(project_id, user.id, str(milestone_id), limit, offset)


@milestones.post("/confirmations", response_model=MilestoneDecision, status_code=201)
def confirm_milestone(
    project_id: str,
    milestone_id: UUID,
    user: CurrentUser,
    service: Milestones,
    body: MilestoneWrite,
    key: Key,
    token: CookieToken,
) -> dict:
    return service.confirm(project_id, user.id, str(milestone_id), body, key, token)
