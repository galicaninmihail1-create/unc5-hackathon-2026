"""Lobby and personal settings endpoints."""

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request

from backend.api.auth import CurrentUser, require_csrf
from backend.api.lobby_models import (
    AvatarProfile,
    AvatarResponse,
    AvatarWrite,
    ConfirmTeam,
    EventWrite,
    LobbyModel,
    OwnSkillProfile,
    SkillWrite,
    TeamSkillProfile,
)
from backend.api.models import Project
from backend.services.lobby import LobbyService


def lobby_service(request: Request) -> LobbyService:
    return request.app.state.lobby


Service = Annotated[LobbyService, Depends(lobby_service)]
Role = Literal["teamlead", "member", "mentor"]


class LobbyMember(LobbyModel):
    id: str
    user_id: str
    display_name: str
    role: Role
    avatar: AvatarProfile
    skills_complete: bool | None


class OwnMembership(LobbyModel):
    id: str
    project_id: str
    role: Role
    state: Literal["pending", "active", "left", "removed"]


class Confirmation(LobbyModel):
    id: str
    author_id: str
    confirmed_at: datetime
    lobby_version: int
    incomplete: bool
    member_ids: list[str]
    reason: str | None = None


class LobbySnapshot(LobbyModel):
    project: Project
    lobby_version: int
    expected_participants: int | None
    active_participants: int
    pending_count: int | None
    members: list[LobbyMember]
    mentor_connected: bool
    confirmation_status: Literal["unconfirmed", "confirmed", "needs_review"]
    confirmation: Confirmation | None
    missing_event_fields: list[str]
    composition_conditions: list[str]
    missing_conditions: list[str]
    case_status: Literal["missing", "ready", "failed"]
    case_version: int | None
    case_version_id: str | None
    effective_case_version_id: str | None
    case_analysis_status: Literal[
        "missing",
        "unavailable",
        "not_requested",
        "queued",
        "running",
        "succeeded",
        "failed",
        "canceled",
        "stale",
    ]
    case_analysis_job_id: str | None
    has_case_proposals: bool
    requirements_status: Literal["missing", "draft", "approved", "needs_review"]
    has_requirements_draft: bool
    has_approved_requirements: bool
    requirements_needs_review: bool
    draft_needs_review: bool
    ready_for_roles: bool
    launch: dict
    ready_for_planning: bool


router = APIRouter(dependencies=[Depends(require_csrf)], tags=["lobby"])


@router.get("/projects/{project_id}/lobby", response_model=LobbySnapshot)
def lobby(project_id: str, user: CurrentUser, service: Service) -> dict:
    return service.snapshot(project_id, user.id)


@router.put("/projects/{project_id}/event", response_model=Project)
def update_event(project_id: str, user: CurrentUser, body: EventWrite, service: Service) -> dict:
    return service.update_event(project_id, user.id, body)


@router.post("/projects/{project_id}/lobby/confirm-team", response_model=LobbySnapshot)
def confirm_team(project_id: str, user: CurrentUser, body: ConfirmTeam, service: Service) -> dict:
    return service.confirm(project_id, user.id, body)


@router.get("/projects/{project_id}/membership/me", response_model=OwnMembership)
def my_membership(project_id: str, user: CurrentUser, service: Service) -> dict:
    return service.my_membership(project_id, user.id)


@router.get("/projects/{project_id}/skills/me", response_model=OwnSkillProfile)
def own_skills(project_id: str, user: CurrentUser, service: Service) -> dict:
    return service.own_skills(project_id, user.id)


@router.put("/projects/{project_id}/skills/me", response_model=OwnSkillProfile)
def save_skills(project_id: str, user: CurrentUser, body: SkillWrite, service: Service) -> dict:
    return service.save_skills(project_id, user.id, body)


@router.get("/projects/{project_id}/skills", response_model=list[TeamSkillProfile])
def team_skills(project_id: str, user: CurrentUser, service: Service) -> list[dict]:
    return service.team_skills(project_id, user.id)


@router.get("/users/me/avatar", response_model=AvatarResponse)
def my_avatar(user: CurrentUser, service: Service) -> dict:
    return service.get_avatar(user.id)


@router.put("/users/me/avatar", response_model=AvatarResponse)
def save_avatar(user: CurrentUser, body: AvatarWrite, service: Service) -> dict:
    return service.save_avatar(user.id, body)
