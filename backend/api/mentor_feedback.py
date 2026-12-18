"""An explicit, shared project remark by a scoped mentor (§23.3)."""

from datetime import datetime
from time import time
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import Field

from backend.api.auth import Auth, CookieToken, CurrentUser, require_csrf
from backend.api.hako import Key
from backend.api.hako_memory import prevent_caching
from backend.api.lobby_models import Label, LobbyModel, ShortText, Version
from backend.api.planning import ERRORS, require_project_member
from backend.services import sync_feed
from backend.services.mentor_feedback import Feedback

router = APIRouter(
    prefix="/projects/{project_id}/mentor/feedback",
    dependencies=[Depends(require_project_member), Depends(require_csrf), Depends(prevent_caching)],
    responses=ERRORS,
    tags=["mentor"],
)
Subject = Literal["task", "project", "milestone", "requirement", "stage"]
FeedbackKind = Literal["comment", "recommendation", "change_request"]
Mark = Literal["needs_decision", "considered"]


class FeedbackWrite(LobbyModel):
    subject: Subject
    target: Label
    expected_task_version: Version | None = None
    kind: FeedbackKind
    text: Annotated[ShortText, Field(min_length=1)]


class FeedbackMark(LobbyModel):
    expected_version: Version
    state: Mark


class FeedbackView(LobbyModel):
    feedback_id: UUID
    member_id: UUID
    subject: Subject
    target: str
    kind: FeedbackKind
    text: str
    created_at: datetime
    version: int
    source: dict[str, UUID | int | None]
    source_current: bool
    state: Mark | Literal["open"]
    allowed_actions: list[Mark]


@router.get("", response_model=list[FeedbackView])
def feedback(
    project_id: UUID,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    with auth.database.transaction() as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        service = Feedback(repo.connection, str(project_id), int(time()))
        member, access, _ = service.scope(user.id)
        return [
            service.view(row, member, access)
            for row in service.visible(member, access)[offset : offset + limit]
        ]


@router.post("", response_model=FeedbackView, status_code=201)
def share(
    project_id: UUID,
    user: CurrentUser,
    body: FeedbackWrite,
    key: Key,
    token: CookieToken,
    auth: Auth,
):
    with auth.database.transaction(write=True) as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        return Feedback(repo.connection, str(project_id), int(time())).create(user.id, key, body)


@router.post("/{feedback_id}/marks", response_model=FeedbackView)
def mark(
    project_id: UUID,
    feedback_id: UUID,
    user: CurrentUser,
    body: FeedbackMark,
    key: Key,
    token: CookieToken,
    auth: Auth,
):
    with auth.database.transaction(write=True) as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        return Feedback(repo.connection, str(project_id), int(time())).mark(
            user.id, str(feedback_id), key, body
        )
