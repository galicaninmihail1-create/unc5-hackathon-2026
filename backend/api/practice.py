"""Private training window with explicit contact, permission and withdrawal."""

from datetime import datetime
from time import time
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import Field, StrictBool

from backend.api.auth import Auth, CookieToken, CurrentUser, require_csrf
from backend.api.hako import Key
from backend.api.hako_discussions import MiniPractice
from backend.api.hako_memory import prevent_caching
from backend.api.lobby_models import Instant, Label, LobbyModel, Version
from backend.api.planning import ERRORS, require_project_member
from backend.services import practice, sync_feed
from backend.services.work_support import Work

router = APIRouter(
    prefix="/projects/{project_id}/practice",
    dependencies=[Depends(require_project_member), Depends(require_csrf), Depends(prevent_caching)],
    responses=ERRORS,
    tags=["skills"],
)

Action = Literal[
    "ask_specialist",
    "ask_manager",
    "defer",
    "decline",
    "no_work",
    "work_found",
    "permit",
    "deny",
    "work_planned",
    "start",
    "stop",
    "complete",
]


class PracticeInterest(MiniPractice):
    direction: Label | None = None


class PracticeAction(LobbyModel):
    expected_version: Version
    expected_basis: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    action: Action
    explicit_consent: StrictBool | None = None
    until: Instant | None = None
    task_id: UUID | None = None


class Exercise(LobbyModel):
    instruction: str
    synthetic_only: Literal[True]
    isolation: str


class PracticeReceipt(LobbyModel):
    id: UUID


class PracticeCard(PracticeReceipt):
    roles: list[Literal["owner", "specialist", "manager"]]
    state: Literal[
        "interest",
        "specialist",
        "deferred",
        "coordination",
        "permission",
        "voting",
        "offered",
        "started",
        "completed",
        "declined",
        "stopped",
        "return_to_work",
        "stale",
    ]
    version: Version
    basis: str
    allowed_actions: list[Action]
    task_id: UUID | None = None
    direction: str | None = None
    candidate_id: UUID | None = None
    participant_id: UUID | None = None
    proposal_id: UUID | None = None
    recipient_ids: list[UUID] | None = None
    request: str | None = None
    reason: str | None = None
    specialist_reply: str | None = None
    deferred_until: datetime | None = None
    return_task_id: UUID | None = None
    exercise: Exercise | None = None


def _context(conn, project_id, user, token):
    project, now = str(project_id), int(time())
    sync_feed.authenticate(conn, user.id, token)
    member, _, epoch = sync_feed.scope_for(conn, project, user.id)
    practice.refresh(conn, project, now)
    return Work(conn, project, now), member, epoch


@router.get("", response_model=list[PracticeCard], response_model_exclude_none=True)
def practice_cards(project_id: UUID, user: CurrentUser, token: CookieToken, auth: Auth):
    with auth.database.transaction(write=True) as repo:
        return practice.view_all(*_context(repo.connection, project_id, user, token))


@router.post("", response_model=PracticeReceipt, status_code=201)
def express_interest(
    project_id: UUID,
    body: PracticeInterest,
    key: Key,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
):
    with auth.database.transaction(write=True) as repo:
        return practice.command(*_context(repo.connection, project_id, user, token), key, body)


@router.post("/{session_id}/actions", response_model=PracticeReceipt)
def practice_action(
    project_id: UUID,
    session_id: UUID,
    body: PracticeAction,
    key: Key,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
):
    with auth.database.transaction(write=True) as repo:
        return practice.command(
            *_context(repo.connection, project_id, user, token), key, body, str(session_id)
        )
