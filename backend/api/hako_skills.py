"""Own tool declarations and evidence-backed work directions."""

from datetime import datetime
from time import time
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Path

from backend.api.auth import Auth, CookieToken, CurrentUser, require_csrf
from backend.api.lobby_models import LobbyModel, Version
from backend.api.planning import ERRORS, Planning, require_project_member
from backend.services import hako_adaptation, hako_tool_profile, sync_feed

router = APIRouter(
    prefix="/projects/{project_id}/skills/me",
    dependencies=[Depends(require_project_member), Depends(require_csrf)],
    responses=ERRORS,
    tags=["skills"],
)

Availability = Literal["unknown", "available", "unavailable"]
Access = Literal["unknown", "free", "paid"]


class ToolChange(LobbyModel):
    expected_version: Version
    availability: Availability
    access: Access


class ToolProfileView(LobbyModel):
    id: str
    availability: Availability
    access: Access
    basis: Literal["declared", "unknown"]
    version: int
    recorded_at: datetime | None


class DirectionEvidence(LobbyModel):
    direction: str
    task_id: UUID
    task_version: int
    result_id: UUID
    result_version: int
    basis: Literal["confirmed_work"] = "confirmed_work"


@router.get("/tools", response_model=list[ToolProfileView])
def tool_profile(project_id: UUID, user: CurrentUser, token: CookieToken, auth: Auth):
    with auth.database.transaction() as repo:
        conn = repo.connection
        sync_feed.authenticate(conn, user.id, token)
        member, _, epoch = sync_feed.scope_for(conn, str(project_id), user.id)
        return hako_tool_profile.profile(conn, member, epoch)


@router.put("/tools/{tool_id}", response_model=ToolProfileView)
def change_tool(
    project_id: UUID,
    tool_id: Annotated[str, Path(min_length=1, max_length=80)],
    body: ToolChange,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
):
    with auth.database.transaction(write=True) as repo:
        conn = repo.connection
        sync_feed.authenticate(conn, user.id, token)
        member, _, epoch = sync_feed.scope_for(conn, str(project_id), user.id)
        return hako_tool_profile.change(conn, member, epoch, tool_id, body, int(time()))


@router.get("/evidence", response_model=list[DirectionEvidence])
def direction_evidence(
    project_id: UUID,
    user: CurrentUser,
    token: CookieToken,
    service: Planning,
):
    return service.direction_evidence(str(project_id), user.id, token)


class CompetenceObservation(LobbyModel):
    basis: Literal["hypothesis"]
    next_step: Literal["offer_checklist", "ask_preferred_depth"]


class CompetenceView(LobbyModel):
    direction: str
    declared_interest: Literal[True] | None
    confirmed_work: list[DirectionEvidence]
    observation: CompetenceObservation


@router.get("/competence", response_model=CompetenceView)
def current_competence(
    project_id: UUID, task_id: UUID, user: CurrentUser, token: CookieToken, auth: Auth
):
    with auth.database.transaction() as repo:
        conn = repo.connection
        sync_feed.authenticate(conn, user.id, token)
        member, role, _ = sync_feed.scope_for(conn, str(project_id), user.id)
        return hako_adaptation.competence(conn, str(project_id), member, role, str(task_id))
