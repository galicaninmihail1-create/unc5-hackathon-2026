"""Project evidence and explicitly started private or team defense practice."""

from time import time
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from pydantic import StrictBool

from backend.api.auth import Auth, CookieToken, CurrentUser, require_csrf
from backend.api.defense_models import (
    DefenseAuditView,
    DefensePackageView,
    DefensePracticeView,
    DefensePracticeWrite,
    DefenseView,
    EpilogueView,
    PresentationView,
    ProjectArchiveWrite,
)
from backend.api.hako import Key
from backend.api.hako_memory import prevent_caching
from backend.api.lobby_models import LobbyModel, Version
from backend.api.planning import ERRORS, require_project_member
from backend.services import (
    defense,
    defense_format,
    defense_training,
    epilogue,
    package_handoffs,
    sync_feed,
)
from backend.services.errors import DomainError

router = APIRouter(
    prefix="/projects/{project_id}/defense",
    dependencies=[Depends(require_project_member), Depends(require_csrf)],
    responses=ERRORS,
    tags=["defense"],
)


@router.get("", response_model=DefenseView)
def read(project_id: UUID, user: CurrentUser, token: CookieToken, auth: Auth):
    with auth.database.transaction() as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        return defense.read(repo.connection, str(project_id), user.id, int(time()))


@router.get("/format", response_model=PresentationView, dependencies=[Depends(prevent_caching)])
def format_view(project_id: UUID, user: CurrentUser, token: CookieToken, auth: Auth):
    with auth.database.transaction() as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        return defense_format.view(repo.connection, str(project_id), user.id, int(time()))


@router.get("/audit", response_model=DefenseAuditView, dependencies=[Depends(prevent_caching)])
def audit(project_id: UUID, user: CurrentUser, token: CookieToken, auth: Auth):
    with auth.database.transaction() as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        return defense.audit(repo.connection, str(project_id), user.id, int(time()))


@router.get("/package", response_model=DefensePackageView, dependencies=[Depends(prevent_caching)])
def read_package(
    project_id: UUID,
    scope: Literal["private", "team"],
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
):
    with auth.database.transaction() as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        return defense.preparation_package(
            repo.connection, str(project_id), user.id, scope, int(time())
        )


@router.get("/package/download")
def download_package(
    project_id: UUID,
    scope: Literal["private", "team"],
    expected_basis: Annotated[str, Query(min_length=64, max_length=64)],
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
):
    with auth.database.transaction(write=True) as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        snapshot = defense.preparation_package(
            repo.connection, str(project_id), user.id, scope, int(time())
        )
        if snapshot["basis"] != expected_basis:
            raise DomainError("version_conflict", "Основания пакета защиты изменились.")
        body = DefensePackageView.model_validate(snapshot).model_dump_json(indent=2)
    return Response(
        content=body,
        media_type="application/json",
        headers={
            "Content-Disposition": 'attachment; filename="hakai-defense.json"',
            "Cache-Control": "no-store",
        },
    )


@router.post(
    "/practice",
    response_model=DefensePracticeView,
    status_code=201,
    dependencies=[Depends(prevent_caching)],
)
def practice(
    project_id: UUID,
    body: DefensePracticeWrite,
    key: Key,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
):
    with auth.database.transaction(write=True) as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        return defense_training.begin(
            repo.connection, str(project_id), user.id, key, body, int(time())
        )


@router.get(
    "/practice/{session_id}",
    response_model=DefensePracticeView,
    dependencies=[Depends(prevent_caching)],
)
def read_practice(
    project_id: UUID, session_id: UUID, user: CurrentUser, token: CookieToken, auth: Auth
):
    with auth.database.transaction() as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        return defense_training.view(
            repo.connection, str(project_id), user.id, str(session_id), int(time())
        )


@router.get("/epilogue", response_model=EpilogueView, dependencies=[Depends(prevent_caching)])
def read_epilogue(project_id: UUID, user: CurrentUser, token: CookieToken, auth: Auth):
    with auth.database.transaction() as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        return epilogue.projection(repo.connection, str(project_id), user.id, int(time()))


@router.get("/epilogue/download")
def download_epilogue(
    project_id: UUID,
    format: Literal["json", "markdown"],
    expected_basis: Annotated[str, Query(min_length=64, max_length=64)],
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
):
    with auth.database.transaction(write=True) as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        content, media_type, extension = epilogue.download(
            repo.connection, str(project_id), user.id, int(time()), format, expected_basis
        )
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="hakai-epilogue.{extension}"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/epilogue/restore", response_model=EpilogueView)
def restore_project(
    project_id: UUID,
    body: ProjectArchiveWrite,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
):
    with auth.database.transaction(write=True) as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        return epilogue.restore(
            repo.connection, str(project_id), user.id, body.expected_archive_version
        )


class PresentationChoice(LobbyModel):
    willing: bool | None
    version: Version


class PresentationChange(LobbyModel):
    willing: StrictBool
    expected_version: Version


@router.get(
    "/participation", response_model=PresentationChoice, dependencies=[Depends(prevent_caching)]
)
def participation(project_id: UUID, user: CurrentUser, token: CookieToken, auth: Auth):
    with auth.database.transaction() as repo:
        conn = repo.connection
        sync_feed.authenticate(conn, user.id, token)
        member, _, epoch = sync_feed.scope_for(conn, str(project_id), user.id)
        return package_handoffs.presentation_choice(conn, member, epoch)


@router.put(
    "/participation", response_model=PresentationChoice, dependencies=[Depends(prevent_caching)]
)
def update_participation(
    project_id: UUID, body: PresentationChange, user: CurrentUser, token: CookieToken, auth: Auth
):
    with auth.database.transaction(write=True) as repo:
        conn = repo.connection
        sync_feed.authenticate(conn, user.id, token)
        member, _, epoch = sync_feed.scope_for(conn, str(project_id), user.id)
        return package_handoffs.change_choice(
            conn, str(project_id), member, epoch, body, int(time())
        )
