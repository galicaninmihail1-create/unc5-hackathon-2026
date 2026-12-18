"""Invitation and membership endpoints."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import Field

from backend.api.auth import CookieToken, CurrentUser, project_membership, require_csrf
from backend.api.models import Model
from backend.services.memberships import MembershipService

router = APIRouter(dependencies=[Depends(require_csrf)], tags=["memberships"])
team = APIRouter(prefix="/projects/{project_id}", dependencies=[Depends(project_membership)])


class InvitationCreate(Model):
    role: Literal["member", "mentor"]
    expires_in_seconds: Annotated[int, Field(strict=True, ge=60, le=604800)] = 86400
    max_uses: Annotated[int, Field(strict=True, ge=1, le=100)] = 1


class Invitation(Model):
    id: str
    project_id: str
    author_id: str
    role: Literal["member", "mentor"]
    created_at: int
    expires_at: int
    revoked_at: int | None
    max_uses: int
    uses: int


class InvitationCreated(Invitation):
    token: str


class AcceptInvitation(Model):
    token: Annotated[str, Field(min_length=1, max_length=128)]


class Membership(Model):
    id: str
    project_id: str
    user_id: str
    display_name: str
    role: Literal["teamlead", "member", "mentor"]
    state: Literal["pending", "active", "left", "removed"]


class ApproveMembership(Model):
    action: Literal["approve"]


class TransferOwnership(Model):
    member_id: Annotated[str, Field(min_length=1, max_length=100)]


def membership_service(request: Request) -> MembershipService:
    return request.app.state.memberships


Service = Annotated[MembershipService, Depends(membership_service)]


@team.post("/invitations", response_model=InvitationCreated, status_code=201)
def create_invitation(
    project_id: str, user: CurrentUser, body: InvitationCreate, service: Service
) -> dict:
    return service.create_invite(
        project_id, user.id, body.role, body.expires_in_seconds, body.max_uses
    )


@team.get("/invitations", response_model=list[Invitation])
def list_invitations(project_id: str, user: CurrentUser, service: Service) -> list[dict]:
    return service.list_invites(project_id, user.id)


@team.delete("/invitations/{invitation_id}", status_code=204)
def revoke_invitation(
    project_id: str, invitation_id: str, user: CurrentUser, service: Service
) -> None:
    service.revoke(project_id, user.id, invitation_id)


@router.post("/invitations/accept", response_model=Membership)
def accept_invitation(
    user: CurrentUser, token: CookieToken, body: AcceptInvitation, service: Service
) -> dict:
    return service.accept(user.id, body.token, token)


@team.get("/members", response_model=list[Membership])
def list_members(project_id: str, user: CurrentUser, service: Service) -> list[dict]:
    return service.list_members(project_id, user.id)


@team.patch("/members/{member_id}", response_model=Membership)
def approve_member(
    project_id: str, member_id: str, body: ApproveMembership, user: CurrentUser, service: Service
) -> dict:
    return service.approve(project_id, user.id, member_id)


@team.delete("/members/{member_id}", status_code=204)
def remove_member(project_id: str, member_id: str, user: CurrentUser, service: Service) -> None:
    service.end(project_id, user.id, member_id)


@router.post("/projects/{project_id}/leave", status_code=204)
def leave_project(project_id: str, user: CurrentUser, service: Service) -> None:
    service.end(project_id, user.id)


@team.post("/transfer-ownership", response_model=Membership)
def transfer_ownership(
    project_id: str, user: CurrentUser, body: TransferOwnership, service: Service
) -> dict:
    return service.transfer(project_id, user.id, body.member_id)


router.include_router(team)
