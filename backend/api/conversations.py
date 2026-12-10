"""Team and personal chat storage API."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import Field, field_validator

from backend.ai.hako_conversation import MessageInput
from backend.api.auth import Auth, CookieToken, CurrentUser, require_csrf
from backend.api.hako import Key
from backend.api.lobby_models import LobbyModel
from backend.api.models import ErrorResponse
from backend.api.planning import ERRORS, require_project_member
from backend.api.sync_models import Cursor
from backend.services import conversations, sync_feed

router = APIRouter(
    prefix="/projects/{project_id}/threads",
    tags=["conversations"],
    responses=ERRORS,
    dependencies=[Depends(require_project_member)],
)
PageLimit = Annotated[int, Query(ge=1, le=50)]


class ChatWrite(MessageInput):
    body: Annotated[str, Field(min_length=1, max_length=4000)]

    @field_validator("body")
    @classmethod
    def valid_text(cls, value: str) -> str:
        value = value.strip()
        if not value or "\x00" in value:
            raise ValueError("Введите текст сообщения.")
        try:
            value.encode("utf-8")
        except UnicodeError:
            raise ValueError("Некорректный текст сообщения.") from None
        return value


class ThreadView(LobbyModel):
    id: UUID
    project_id: UUID
    kind: Literal["team", "private"]


class MessageView(LobbyModel):
    id: UUID
    thread_id: UUID
    author_id: UUID | None
    author_kind: Literal["participant", "hako"]
    created_at: datetime
    body: str
    task_id: UUID | None
    reply_to: UUID | None


class MessagePage(LobbyModel):
    messages: list[MessageView]
    next_cursor: str | None


@router.get("", response_model=list[ThreadView])
def threads(project_id: UUID, user: CurrentUser, token: CookieToken, auth: Auth) -> list:
    with auth.database.transaction() as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        return conversations.list_spaces(repo.connection, str(project_id), user.id)


@router.get("/{thread_id}/messages", response_model=MessagePage)
def history(
    project_id: UUID,
    thread_id: UUID,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
    task_id: UUID | None = None,
    cursor: Cursor | None = None,
    limit: PageLimit = 30,
) -> dict:
    with auth.database.transaction() as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        return conversations.history(
            repo.connection, str(project_id), user.id, str(thread_id), task_id, cursor, limit
        )


@router.post(
    "/{thread_id}/messages",
    response_model=MessageView,
    status_code=201,
    dependencies=[Depends(require_csrf)],
    responses={429: {"model": ErrorResponse, "description": "Слишком частая запись сообщений"}},
)
def send(
    project_id: UUID,
    thread_id: UUID,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
    body: ChatWrite,
    key: Key,
) -> dict:
    with auth.database.transaction(write=True) as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        return conversations.append(
            repo.connection, str(project_id), user.id, str(thread_id), body, key
        )
