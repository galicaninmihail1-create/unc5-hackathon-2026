"""Questions to a scoped human mentor or the responsible project participant."""

from time import time
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import Field

from backend.api.auth import Auth, CookieToken, CurrentUser, require_csrf
from backend.api.hako import Key
from backend.api.lobby_models import LobbyModel, Version
from backend.api.planning import ERRORS, require_project_member
from backend.services import mentor_questions, sync_feed

router = APIRouter(
    prefix="/projects/{project_id}/mentor/questions",
    dependencies=[Depends(require_project_member), Depends(require_csrf)],
    responses=ERRORS,
    tags=["mentor"],
)
Text = Annotated[str, Field(min_length=1, max_length=1500)]


Topic = Literal[
    "defense_duration", "submission_format", "tools", "projector", "screen", "rules", "case"
]
Priority = Literal["low", "normal", "high", "critical"]


class MentorQuestionWrite(LobbyModel):
    text: Text
    task_id: UUID | None = None
    requirement_id: UUID | None = None
    topic: Topic | None = None
    priority: Priority | None = None
    attempts: Text | None = None
    needed: Text | None = None


class MentorQuestionReply(LobbyModel):
    text: Text
    source_label: Annotated[str, Field(min_length=1, max_length=200)] | None = None
    expected_version: Version


class MentorQuestionSource(LobbyModel):
    requirement_id: UUID
    revision_id: UUID


class QuestionDetails(LobbyModel):
    asker_membership_id: UUID
    created_at: int
    topic: Topic | None
    checked_case_id: UUID | None
    checked_revision_id: UUID | None
    channel: Literal["document", "mentor", "responsible", "no_channel"]
    priority: Priority | None
    attempts: str | None
    needed: str | None
    answer_source: Literal["case", "requirement", "human"] | None
    source_id: UUID | None
    source_label: str | None
    answered_at: int | None
    source_current: bool


class MentorQuestionView(LobbyModel):
    question_id: UUID
    version: int
    task_id: UUID | None
    text: str
    answer: str | None
    status: Literal["routed", "answered", "no_channel"]
    details: QuestionDetails | None = None
    source_refs: list[MentorQuestionSource]
    allowed_actions: list[str]


@router.post(
    "", response_model_exclude_unset=True, response_model=MentorQuestionView, status_code=201
)
def submit(
    project_id: UUID,
    body: MentorQuestionWrite,
    key: Key,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
) -> dict:
    with auth.database.transaction(write=True) as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        return mentor_questions.submit(
            repo.connection, str(project_id), user.id, key, body, int(time())
        )


@router.get("", response_model_exclude_unset=True, response_model=list[MentorQuestionView])
def list_questions(
    project_id: UUID,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
    limit: Annotated[int, Query(ge=1, le=50)] = 30,
    offset: Annotated[int, Query(ge=0, le=2**31 - 1)] = 0,
) -> list[dict]:
    with auth.database.transaction() as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        return mentor_questions.listing(
            repo.connection,
            str(project_id),
            user.id,
            int(time()),
            limit,
            offset,
        )


@router.get("/{question_id}", response_model_exclude_unset=True, response_model=MentorQuestionView)
def read(
    project_id: UUID, question_id: UUID, user: CurrentUser, token: CookieToken, auth: Auth
) -> dict:
    with auth.database.transaction() as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        return mentor_questions.read(
            repo.connection, str(project_id), user.id, str(question_id), int(time())
        )


@router.post(
    "/{question_id}/reply", response_model_exclude_unset=True, response_model=MentorQuestionView
)
def reply(
    project_id: UUID,
    question_id: UUID,
    body: MentorQuestionReply,
    key: Key,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
) -> dict:
    with auth.database.transaction(write=True) as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        return mentor_questions.reply(
            repo.connection, str(project_id), user.id, str(question_id), key, body, int(time())
        )
