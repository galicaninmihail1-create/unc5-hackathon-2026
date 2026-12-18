"""Own tool declarations and evidence-backed work directions."""

from datetime import datetime
from time import time
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Path

from backend.ai.hako_tools import ALIASES
from backend.api.auth import Auth, CookieToken, CurrentUser, require_csrf
from backend.api.hako_memory import prevent_caching
from backend.api.lobby_models import LobbyModel, Version
from backend.api.models import ExplicitConfirmation
from backend.api.planning import ERRORS, Planning, require_project_member
from backend.services import hako_adaptation, hako_tool_profile, package_delivery, sync_feed

router = APIRouter(
    prefix="/projects/{project_id}/skills/me",
    dependencies=[Depends(require_project_member), Depends(require_csrf), Depends(prevent_caching)],
    responses=ERRORS,
    tags=["skills"],
)

Availability = Literal["unknown", "available", "unavailable", "limited", "exhausted"]
Access = Literal["unknown", "free", "paid", "api", "local", "corporate"]


class ToolChange(LobbyModel):
    expected_version: Version
    availability: Availability
    access: Access


class ToolProfileView(LobbyModel):
    id: str
    listed: bool = False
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
        return [
            item | {"listed": item["id"] in ALIASES}
            for item in hako_tool_profile.profile(conn, member, epoch)
        ]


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
        item = hako_tool_profile.change(conn, member, epoch, tool_id, body, int(time()))
        package_delivery.refresh(conn, str(project_id))
        return item | {"listed": item["id"] in ALIASES}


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


Familiarity = Literal["unknown", "new", "some", "familiar"]
Depth = Literal["hint", "explain", "practice"]


class Declaration(LobbyModel):
    familiarity: Familiarity
    basis: Literal["declared", "unknown"]
    depth: Depth | None
    version: Version


class DirectionWrite(LobbyModel):
    task_id: UUID
    expected_version: Version
    familiarity: Familiarity
    depth: Depth | None = None
    explicit_consent: ExplicitConfirmation


class AssistanceDepth(LobbyModel):
    depth: Literal["hint", "explain", "practice", "clarify"]
    source: Literal["request", "preference", "hypothesis"]
    need: str
    priority: str
    is_assigned: bool
    remaining_seconds_at_request: int | None
    show_key_concepts: bool
    dependency_count: int


class CompetenceView(LobbyModel):
    declaration: Declaration
    assistance: AssistanceDepth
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
        member, role, epoch = sync_feed.scope_for(conn, str(project_id), user.id)
        return hako_adaptation.competence(
            conn, str(project_id), member, role, str(task_id), epoch=epoch
        )


@router.put("/competence", response_model=CompetenceView)
def change_direction(
    project_id: UUID, body: DirectionWrite, user: CurrentUser, token: CookieToken, auth: Auth
):
    with auth.database.transaction(write=True) as repo:
        conn = repo.connection
        sync_feed.authenticate(conn, user.id, token)
        member, role, epoch = sync_feed.scope_for(conn, str(project_id), user.id)
        args = conn, str(project_id), member, role, str(body.task_id)
        scope = hako_adaptation.competence(*args, epoch=epoch)
        hako_adaptation.record_preference(
            conn,
            member,
            epoch,
            scope["direction"],
            body.expected_version,
            body.familiarity,
            body.depth,
        )
        package_delivery.refresh(conn, str(project_id))
        return hako_adaptation.competence(*args, epoch=epoch)


Activity = Literal["coding", "chat", "design", "video", "testing", "diagram", "research"]


class CatalogueEntry(LobbyModel):
    id: str
    name: str
    aliases: list[str]
    category: Activity
    capability: str
    limitation: str
    source: str
    checked_on: str
    trust: Literal["identity_and_category"]
    free_access: Literal["unknown"]
    paid_profile: Literal["unknown", "individual_if_declared"]


class ToolOption(LobbyModel):
    id: str
    availability: Availability
    access: Access
    instruction: str


class ToolRecommendation(LobbyModel):
    task_id: UUID
    task_version: Version
    activity: Activity
    options: list[ToolOption]
    manual: str
    checks: list[str]
    declared_free_option: bool
    guidance: AssistanceDepth
    result: str


@router.get("/catalogue", response_model=list[CatalogueEntry])
def tool_catalogue():
    from backend.ai.hako_tools import catalogue

    return catalogue()


@router.get("/recommendations", response_model=ToolRecommendation)
def tool_options(
    project_id: UUID,
    task_id: UUID,
    activity: Activity,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
    ai_permitted: bool = False,
):
    """A working aid only. No setting here grants permission to transfer any data."""
    from datetime import UTC

    from backend.ai.hako_tools import recommendations
    from backend.services.errors import not_found
    from backend.services.planning import _require_working_task
    from backend.services.task_execution import can_execute

    with auth.database.transaction() as repo:
        conn = repo.connection
        sync_feed.authenticate(conn, user.id, token)
        member, role, epoch = sync_feed.scope_for(conn, str(project_id), user.id)
        task = _require_working_task(conn, str(project_id), str(task_id))
        if not can_execute(task, member, role):
            raise not_found("Задача")
        guidance = hako_adaptation.competence(
            conn, str(project_id), member, role, str(task_id), epoch=epoch, at=datetime.now(UTC)
        )["assistance"]
        selection = recommendations(
            hako_tool_profile.declarations(conn, member, epoch), activity, allow_ai=ai_permitted
        )
        if guidance["show_key_concepts"]:
            selection["manual"] = "Разберите один вход на небольшом примере. " + selection["manual"]
        if guidance["need"] == "diagnose":
            selection["manual"] = "Сначала воспроизведите препятствие. " + selection["manual"]
        return selection | {
            "task_id": task_id,
            "task_version": task["version"],
            "guidance": guidance,
            "result": task["expected_result"],
        }
