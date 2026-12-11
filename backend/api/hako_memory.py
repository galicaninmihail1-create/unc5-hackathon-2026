"""Owner-only API for personal memory and version-bound consent."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from pydantic import Field, StringConstraints, model_validator

from backend.ai.hako_dialogue import MemoryCategory
from backend.ai.hako_memory import ConsentState
from backend.api.auth import Auth, CookieToken, CurrentUser, require_csrf
from backend.api.hako import Key
from backend.api.lobby_models import LobbyModel
from backend.api.planning import ERRORS, require_project_member
from backend.services import hako_memory, sync_feed


def prevent_caching(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(
    prefix="/projects/{project_id}/memory",
    tags=["personal-memory"],
    responses=ERRORS,
    dependencies=[Depends(require_project_member), Depends(prevent_caching)],
)
Limit = Annotated[int, Query(ge=1, le=50)]
Offset = Annotated[int, Query(ge=0, le=2**31 - 1)]


class MemoryRevision(LobbyModel):
    id: UUID
    version: int
    state_version: int
    state: ConsentState
    category: MemoryCategory
    kind: Literal["claim", "hypothesis", "draft"]
    body: str
    historical: bool
    origin: Literal["dialogue_excerpt", "owner_correction"]
    source_id: UUID
    source_author_id: UUID
    source_version: int
    source_at: datetime
    recorded_at: datetime
    decided_at: datetime | None


class MemoryDecision(LobbyModel):
    version: Annotated[int, Field(ge=1, strict=True)]
    expected_state_version: Annotated[int, Field(ge=1, strict=True)]
    action: Literal["accept", "refuse", "defer", "correct", "revoke", "exclude"]
    body: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
        | None
    ) = None

    @model_validator(mode="after")
    def check_body(self):
        if (self.action == "correct") != (self.body is not None):
            raise ValueError("Текст требуется только для исправления.")
        if self.body is not None:
            try:
                self.body.encode("utf-8")
            except UnicodeError:
                raise ValueError("Некорректный текст сведения.") from None
            if "\x00" in self.body:
                raise ValueError("Некорректный текст сведения.")
        return self


@router.get("", response_model=list[MemoryRevision])
def list_memory(
    project_id: UUID,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
    limit: Limit = 30,
    offset: Offset = 0,
) -> list[dict]:
    with auth.database.transaction() as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        member = hako_memory.owner(repo.connection, str(project_id), user.id)
        return hako_memory.listing(repo.connection, member, limit, offset)


@router.get("/{memory_id}/revisions", response_model=list[MemoryRevision])
def list_revisions(
    project_id: UUID,
    memory_id: UUID,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
    limit: Limit = 30,
    offset: Offset = 0,
) -> list[dict]:
    with auth.database.transaction() as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        member = hako_memory.owner(repo.connection, str(project_id), user.id)
        return hako_memory.listing(repo.connection, member, limit, offset, str(memory_id))


@router.post(
    "/{memory_id}/decisions", response_model=MemoryRevision, dependencies=[Depends(require_csrf)]
)
def decide(
    project_id: UUID,
    memory_id: UUID,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
    key: Key,
    body: MemoryDecision,
) -> dict:
    with auth.database.transaction(write=True) as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        member = hako_memory.owner(repo.connection, str(project_id), user.id)
        return hako_memory.decision(repo.connection, member, str(memory_id), key, body.model_dump())
