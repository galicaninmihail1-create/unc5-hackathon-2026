"""Public minimal moderation cases, including for a removed subject."""

from time import time
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import Field, model_validator

from backend.api.auth import Auth, CookieToken, CurrentUser, require_csrf
from backend.api.hako import Key
from backend.api.hako_memory import prevent_caching
from backend.api.lobby_models import LobbyModel, Version
from backend.api.planning import ERRORS
from backend.database.membership import active_role
from backend.services import discussion_disputes, sync_feed
from backend.services.errors import not_found


def require_case_or_project(project_id: str, user: CurrentUser, token: CookieToken, auth: Auth):
    with auth.database.transaction() as repo:
        conn = repo.connection
        sync_feed.authenticate(conn, user.id, token)
        if active_role(conn, project_id, user.id) is None and not (
            discussion_disputes.list_for_user(conn, project_id, user.id, 1, 0)
        ):
            raise not_found("Проект")


router = APIRouter(
    prefix="/projects/{project_id}/discussion-disputes",
    tags=["discussion-disputes"],
    responses=ERRORS,
    dependencies=[
        Depends(require_case_or_project),
        Depends(require_csrf),
        Depends(prevent_caching),
    ],
)


class DisputeMaterial(LobbyModel):
    side: Literal["subject", "initiator"]
    kind: Literal["statement", "objection", "decline"]
    body: str


class ModerationSnapshot(LobbyModel):
    basis: Literal["safety", "communication", "project_exclusion", "responsibility_change"]
    roster_version: int
    close_round_version: int | None
    close_ballots: dict[str, int]
    excluded_vote: Literal["accept", "refuse", "defer", "withdraw"] | None
    recorded_dissent: bool
    automatic_hold: bool
    responsibility_decision_id: UUID | None = None


class ReviewEvidence(LobbyModel):
    problem_open: bool | None
    critical_task: bool | None
    prior_verdicts: list[Literal["insufficient"]]
    moderation_bases: list[str]
    current_rationale: str | None


class DisputeView(LobbyModel):
    dispute_id: UUID
    version: int
    status: Literal[
        "open", "appointment_pending", "under_review", "justified", "unjustified", "insufficient"
    ]
    hold: bool
    allowed_actions: list[str]
    reason: str | None
    materials: list[DisputeMaterial] = Field(default_factory=list)
    moderation_snapshot: ModerationSnapshot | None = None
    candidate_id: UUID | None = None
    suggested_reviewer_id: UUID | None = None
    evidence: ReviewEvidence | None = None


class DisputeWrite(LobbyModel):
    expected_version: Version
    action: Literal[
        "nominate",
        "approve",
        "accept",
        "resolve",
        "submit_statement",
        "object",
        "decline_return",
        "settle",
    ]
    candidate_id: UUID | None = None
    verdict: Literal["justified", "unjustified", "insufficient"] | None = None
    reason: Annotated[str, Field(min_length=1, max_length=1000)] | None = None

    @model_validator(mode="after")
    def fields(self):
        if (self.action == "nominate") != (self.candidate_id is not None):
            raise ValueError("Кандидат требуется только для назначения.")
        if self.action == "resolve":
            if self.verdict is None or self.reason is None:
                raise ValueError("Укажите решение и основание.")
        elif self.action in {"submit_statement", "object"}:
            if self.reason is None or self.verdict is not None:
                raise ValueError("Укажите пояснение.")
        elif self.verdict is not None or self.reason is not None:
            raise ValueError("Уберите лишние поля.")
        return self


@router.get("", response_model=list[DisputeView])
def disputes(
    project_id: UUID,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
    limit: Annotated[int, Query(ge=1, le=50)] = 30,
    offset: Annotated[int, Query(ge=0, le=2**31 - 1)] = 0,
):
    with auth.database.transaction() as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        return discussion_disputes.list_for_user(
            repo.connection, str(project_id), user.id, limit, offset
        )


@router.get("/{dispute_id}", response_model=DisputeView)
def dispute(
    project_id: UUID,
    dispute_id: UUID,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
):
    with auth.database.transaction() as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        return discussion_disputes.read(repo.connection, str(project_id), user.id, str(dispute_id))


@router.post("/{dispute_id}/actions", response_model=DisputeView)
def execute(
    project_id: UUID,
    dispute_id: UUID,
    body: DisputeWrite,
    key: Key,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
):
    with auth.database.transaction(write=True) as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        return discussion_disputes.act(
            repo.connection,
            str(project_id),
            user.id,
            str(dispute_id),
            key,
            action=body.action,
            expected_version=body.expected_version,
            candidate=str(body.candidate_id) if body.candidate_id else None,
            verdict=body.verdict,
            reason=body.reason,
            now=int(time()),
        )


class Recusal(LobbyModel):
    expected_version: Version


@router.post("/{dispute_id}/recusals", status_code=204)
def recuse(
    project_id: UUID,
    dispute_id: UUID,
    body: Recusal,
    key: Key,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
):
    with auth.database.transaction(write=True) as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        discussion_disputes.act(
            repo.connection,
            str(project_id),
            user.id,
            str(dispute_id),
            key,
            action="recuse",
            expected_version=body.expected_version,
            now=int(time()),
        )
