"""Project evidence and explicitly started private or team defense practice."""

from time import time
from uuid import UUID

from fastapi import APIRouter, Depends

from backend.api.auth import Auth, CookieToken, CurrentUser, require_csrf
from backend.api.defense_models import DefensePracticeView, DefensePracticeWrite, DefenseView
from backend.api.hako import Key
from backend.api.planning import ERRORS, require_project_member
from backend.services import defense, sync_feed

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
