"""Public project approval, voting and delegation commands."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request

from backend.api.auth import CookieToken, CurrentUser, require_csrf
from backend.api.governance_models import (
    GovernanceDelegationView,
    GovernanceProposalView,
    GovernanceProposalWrite,
    GovernanceState,
    GovernanceVersionWrite,
    GovernanceVoteWrite,
)
from backend.api.hako import Key
from backend.api.planning import ERRORS, require_project_member
from backend.services.governance import GovernanceService

router = APIRouter(
    prefix="/projects/{project_id}/governance",
    dependencies=[Depends(require_project_member), Depends(require_csrf)],
    responses=ERRORS,
    tags=["governance"],
)
Limit = Annotated[int, Query(ge=1, le=50)]
Offset = Annotated[int, Query(ge=0, le=2**31 - 1)]


def governance_service(request: Request) -> GovernanceService:
    return request.app.state.governance


Governance = Annotated[GovernanceService, Depends(governance_service)]


@router.get("", response_model=GovernanceState)
def read(project_id: UUID, user: CurrentUser, token: CookieToken, service: Governance):
    return service.state(str(project_id), user.id, token)


@router.get("/proposals", response_model=list[GovernanceProposalView])
def proposals(
    project_id: UUID,
    user: CurrentUser,
    token: CookieToken,
    service: Governance,
    limit: Limit = 30,
    offset: Offset = 0,
):
    return service.list(str(project_id), user.id, token, limit, offset)


@router.get("/proposals/{proposal_id}", response_model=GovernanceProposalView)
def proposal(
    project_id: UUID,
    proposal_id: UUID,
    user: CurrentUser,
    token: CookieToken,
    service: Governance,
):
    return service.get(str(project_id), user.id, token, str(proposal_id))


@router.post("/proposals", response_model=GovernanceProposalView, status_code=201)
def propose(
    project_id: UUID,
    body: GovernanceProposalWrite,
    key: Key,
    user: CurrentUser,
    token: CookieToken,
    service: Governance,
):
    return service.propose(str(project_id), user.id, token, key, body)


@router.post("/proposals/{proposal_id}/votes", response_model=GovernanceProposalView)
def vote(
    project_id: UUID,
    proposal_id: UUID,
    body: GovernanceVoteWrite,
    key: Key,
    user: CurrentUser,
    token: CookieToken,
    service: Governance,
):
    return service.act(
        str(project_id),
        user.id,
        token,
        key,
        str(proposal_id),
        body.expected_version,
        "vote",
        body.vote,
    )


@router.post("/proposals/{proposal_id}/finalize", response_model=GovernanceProposalView)
def finalize(
    project_id: UUID,
    proposal_id: UUID,
    body: GovernanceVersionWrite,
    key: Key,
    user: CurrentUser,
    token: CookieToken,
    service: Governance,
):
    return service.act(
        str(project_id), user.id, token, key, str(proposal_id), body.expected_version, "finalize"
    )


@router.post("/proposals/{proposal_id}/responsibility", response_model=GovernanceProposalView)
def accept_responsibility(
    project_id: UUID,
    proposal_id: UUID,
    body: GovernanceVersionWrite,
    key: Key,
    user: CurrentUser,
    token: CookieToken,
    service: Governance,
):
    return service.act(
        str(project_id),
        user.id,
        token,
        key,
        str(proposal_id),
        body.expected_version,
        "accept_responsibility",
    )


@router.post(
    "/proposals/{proposal_id}/decline-responsibility", response_model=GovernanceProposalView
)
def decline_responsibility(
    project_id: UUID,
    proposal_id: UUID,
    body: GovernanceVersionWrite,
    key: Key,
    user: CurrentUser,
    token: CookieToken,
    service: Governance,
):
    return service.act(
        str(project_id),
        user.id,
        token,
        key,
        str(proposal_id),
        body.expected_version,
        "decline_responsibility",
    )


@router.get("/delegations", response_model=list[GovernanceDelegationView])
def delegations(
    project_id: UUID,
    user: CurrentUser,
    token: CookieToken,
    service: Governance,
    limit: Limit = 30,
    offset: Offset = 0,
):
    return service.delegations(str(project_id), user.id, token, limit, offset)


@router.post("/delegations/{delegation_id}/{action}", response_model=GovernanceDelegationView)
def delegation_action(
    project_id: UUID,
    delegation_id: UUID,
    action: Literal["accept", "revoke"],
    body: GovernanceVersionWrite,
    key: Key,
    user: CurrentUser,
    token: CookieToken,
    service: Governance,
):
    return service.delegation(
        str(project_id), user.id, token, key, str(delegation_id), body.expected_version, action
    )
