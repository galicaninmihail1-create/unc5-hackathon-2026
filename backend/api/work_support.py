"""Private work assistance, explicit specialist requests and minimal escalations."""

from datetime import UTC, datetime
from time import time
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from pydantic import Field

from backend.api.auth import Auth, CookieToken, CurrentUser, require_csrf
from backend.api.governance_models import GovernanceRouteReplan
from backend.api.hako import Key
from backend.api.lobby_models import Instant, LobbyModel, Version
from backend.api.plan_models import Intervals, Reservation
from backend.api.planning import ERRORS, Planning, require_project_member
from backend.database.defense import project_completed
from backend.services import hako_diagnostics, replanning, sync_feed, work_review, work_support
from backend.services.errors import not_found
from backend.services.hako_diagnostics import AttemptWrite

router = APIRouter(
    prefix="/projects/{project_id}/work-support",
    dependencies=[Depends(require_project_member), Depends(require_csrf)],
    responses=ERRORS,
    tags=["work-support"],
)

Action = Literal[
    "request_specialist",
    "accept",
    "decline",
    "defer",
    "answer",
    "withdraw",
    "report_unresolved",
    "consent_escalation",
    "revoke_escalation",
    "confirm_blocked",
    "still_working",
    "dismiss",
    "resume",
]


class SupportAction(LobbyModel):
    action: Action
    expected_version: Version
    expected_basis: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    until: Instant | None = None
    advice: Annotated[str, Field(min_length=1, max_length=1500)] | None = None


class WorkFact(LobbyModel):
    task_id: UUID
    circumstance: str
    affected_task_ids: list[UUID]
    action: str
    responsible_id: UUID
    consequence: Literal["dependency_blocked", "work_blocked"]


class PrivateSteps(LobbyModel):
    question_id: UUID | None
    candidate_id: UUID | None
    escalation_recipient_ids: list[UUID]
    suggested_steps: list[str]
    mentor_available: bool
    fallback: str | None
    specialist_preview: WorkFact


class SupportCard(LobbyModel):
    id: UUID
    version: Version
    basis: str
    fact: WorkFact
    role: Literal["assignee", "specialist", "responsible"]
    severity: Literal["warning", "high", "critical"]
    private: PrivateSteps | None
    contact_state: (
        Literal[
            "requested",
            "deferred",
            "accepted",
            "declined",
            "answered",
            "expired",
            "withdrawn",
            "stale",
        ]
        | None
    )
    until: datetime | None
    deferred_until: datetime | None
    advice: str | None
    escalated: bool
    allowed_actions: list[Action]


@router.get("", response_model=list[SupportCard])
def current(
    project_id: UUID, user: CurrentUser, token: CookieToken, auth: Auth, response: Response
):
    response.headers["Cache-Control"] = "private, no-store"
    with auth.database.transaction() as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        return work_support.listing(repo.connection, str(project_id), user.id, int(time()))


@router.post("/{support_id}/actions", response_model=SupportCard)
def act(
    project_id: UUID,
    support_id: UUID,
    body: SupportAction,
    key: Key,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
    response: Response,
):
    response.headers["Cache-Control"] = "private, no-store"
    with auth.database.transaction(write=True) as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        return work_support.act(
            repo.connection, str(project_id), user.id, str(support_id), key, body, int(time())
        )


class ScheduledTask(LobbyModel):
    id: UUID
    version: Version
    assignee_membership_id: UUID | None
    additional_assignee_membership_ids: list[UUID]
    deadline: datetime | None
    work_intervals: Intervals
    depends_on: list[UUID]
    contract_revision_ids: list[UUID]
    status: str
    priority: str
    required: bool


class RouteRecommendation(LobbyModel):
    task_id: UUID
    basis: str
    source_blocker_id: UUID | None
    consequence: str
    benefit: str
    new_risk: str
    next_step: str
    proposal: GovernanceRouteReplan | None
    missing_resource: bool


class RouteRecord(LobbyModel):
    revision: int
    decision_id: UUID
    created_at: datetime


class OperatingRoute(LobbyModel):
    plan_id: UUID
    revision: Version
    basis: str
    tasks: list[ScheduledTask]
    reservations: list[Reservation]
    submission_deadline: datetime | None
    defense_at: datetime | None
    recommendations: list[RouteRecommendation]
    affected_task_ids: list[UUID]
    required_coverage_ids: list[UUID]
    test_first: list[UUID]
    can_run_in_parallel: list[UUID]
    optional_scope: list[UUID]
    history: list[RouteRecord]


@router.get("/route", response_model=OperatingRoute, response_model_exclude_none=True)
def route(
    project_id: UUID,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
    service: Planning,
    response: Response,
):
    response.headers["Cache-Control"] = "private, no-store"
    with auth.database.transaction() as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        return replanning.view(
            repo.connection, str(project_id), user.id, int(time()), service.clock()
        )


class AttemptReceipt(LobbyModel):
    attempt_id: UUID
    basis: Literal["reported_attempt"] = "reported_attempt"


@router.post("/tasks/{task_id}/attempts", response_model=AttemptReceipt, status_code=201)
def record_attempt(
    project_id: UUID,
    task_id: UUID,
    body: AttemptWrite,
    key: Key,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
    response: Response,
):
    response.headers["Cache-Control"] = "private, no-store"
    with auth.database.transaction(write=True) as repo:
        conn = repo.connection
        sync_feed.authenticate(conn, user.id, token)
        now = datetime.fromtimestamp(time(), UTC)
        if project_completed(conn, str(project_id)):
            raise not_found("Рабочая задача")
        identifier = hako_diagnostics.record_attempt(
            conn, str(project_id), user.id, str(task_id), key, body, now=now
        )
        work_support.diagnostic_retry(conn, str(project_id), user.id, str(task_id), now)
        return {"attempt_id": identifier}


class ReviewSignal(LobbyModel):
    task_id: UUID
    reasons: list[str]
    task_version: Version
    deadline: datetime | None
    responsible_id: UUID | None
    affected_task_ids: list[UUID]
    action: Literal["check_inputs", "arrange_help", "review_route"]


@router.get("/review", response_model=list[ReviewSignal])
def review(project_id: UUID, user: CurrentUser, token: CookieToken, auth: Auth, response: Response):
    response.headers["Cache-Control"] = "private, no-store"
    with auth.database.transaction() as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        return work_review.review(repo.connection, str(project_id), user.id, int(time()))
