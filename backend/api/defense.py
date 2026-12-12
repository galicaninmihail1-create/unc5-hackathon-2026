"""Project evidence and explicitly started private or team defense practice."""

from time import time
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response

from backend.api.auth import Auth, CookieToken, CurrentUser, require_csrf
from backend.api.defense_models import (
    DefenseAuditView,
    DefensePracticeView,
    DefensePracticeWrite,
    DefenseView,
    EpilogueView,
    ProjectArchiveWrite,
)
from backend.api.hako import Key
from backend.api.planning import ERRORS, require_project_member
from backend.services import defense, epilogue, sync_feed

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


@router.get("/audit", response_model=DefenseAuditView)
def audit(project_id: UUID, user: CurrentUser, token: CookieToken, auth: Auth):
    with auth.database.transaction() as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        return defense.audit(repo.connection, str(project_id), user.id, int(time()))


@router.post("/practice", response_model=DefensePracticeView, status_code=201)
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
        return defense.practice(repo.connection, str(project_id), user.id, key, body, int(time()))


@router.get("/practice/{session_id}", response_model=DefensePracticeView)
def read_practice(
    project_id: UUID, session_id: UUID, user: CurrentUser, token: CookieToken, auth: Auth
):
    with auth.database.transaction() as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        return defense.read_practice(
            repo.connection, str(project_id), user.id, str(session_id), int(time())
        )


@router.get("/epilogue", response_model=EpilogueView)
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
    with auth.database.transaction() as repo:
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
