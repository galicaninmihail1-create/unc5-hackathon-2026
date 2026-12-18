"""Versioned contracts for project approvals, votes and scoped grants."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, JsonValue

from backend.api.lobby_models import Instant, LobbyModel, Version
from backend.api.plan_models import Intervals, Reservation

Mode = Literal["solo", "teamlead", "collective", "delegated"]
Vote = Literal["yes", "no", "abstain"]
Kind = Literal[
    "mode",
    "delegate",
    "revoke_delegation",
    "ownership",
    "responsibility",
    "external_transfer",
    "external_dialogue_transfer",
    "declare_readiness",
    "record_defense",
    "record_result",
    "defense_format",
    "submit_project",
    "finalize_project",
    "archive_project",
    "requirements",
    "concept",
    "roles",
    "roles_reconfirm",
    "passport",
    "architecture",
    "plan",
    "replan",
    "appoint_reviewer",
    "merge_problem",
]
CoordinatorAction = Literal[
    "requirements",
    "concept",
    "roles",
    "roles_reconfirm",
    "passport",
    "architecture",
    "plan",
    "replan",
    "responsibility",
    "moderate_discussion",
    "invite_mentor",
]
Reason = Annotated[str, Field(min_length=1, max_length=1000)]


class GovernanceModeChange(LobbyModel):
    mode: Literal["solo", "teamlead", "collective"]
    leader_id: UUID | None = None
    reason: Reason


class GovernanceGrant(LobbyModel):
    recipient_id: UUID
    scope: Literal["coordinator", "team_mentor"]
    actions: Annotated[set[CoordinatorAction], Field(max_length=12)] = Field(default_factory=set)
    expires_at: Instant
    reason: Reason


class GovernanceRecipient(LobbyModel):
    recipient_id: UUID
    reason: Reason


class GovernanceRevoke(LobbyModel):
    delegation_id: UUID
    reason: Reason


class GovernanceResponsibility(GovernanceRecipient):
    task_id: UUID
    expected_version: Version


class ReviewResponsibility(LobbyModel):
    field: Literal["reviewer"]
    task_id: UUID
    expected_version: Version
    reviewer_membership_id: UUID | None
    reason: Reason


class GovernanceReplan(GovernanceResponsibility):
    field: Literal["responsibility"] = "responsibility"


class GovernanceCalendarReplan(LobbyModel):
    field: Literal["calendar"]
    task_id: UUID
    expected_version: Version
    planned_start: Instant | None
    planned_end: Instant | None
    deadline: Instant | None
    work_intervals: Intervals
    reason: Reason


class GovernanceReviewer(GovernanceRecipient):
    dispute_id: UUID
    expected_version: Version


class GovernanceProblemMerge(LobbyModel):
    retained_episode_id: UUID
    duplicate_episode_id: UUID
    reason: Reason


class GovernanceProposalWrite(LobbyModel):
    expected_version: Version
    decision_kind: Kind
    payload: dict[str, JsonValue]
    deadline_at: Instant | None = None
    urgency_reason: Reason | None = None


class GovernanceVoteWrite(LobbyModel):
    expected_version: Version
    vote: Vote


class GovernanceVersionWrite(LobbyModel):
    expected_version: Version


class GovernanceState(LobbyModel):
    mode: Mode
    owner_id: UUID
    coordinator_id: UUID | None
    version: int
    project_kind: Literal["hackathon", "own"]
    eligible_count: int
    allowed_actions: list[str]


class GovernanceProposalView(LobbyModel):
    proposal_id: UUID
    version: int
    status: Literal["pending", "accepted", "rejected", "stale", "blocked"]
    decision_kind: Kind | Literal["practice_window"]
    payload: dict[str, JsonValue]
    eligible_count: int
    quorum: int
    required_yes: int
    yes: int
    no: int
    abstain: int
    vote: Vote | None
    deadline_at: datetime
    urgency_reason: str | None
    result_ref: str | None
    error_code: str | None
    allowed_actions: list[str]


class GovernanceDelegationView(LobbyModel):
    delegation_id: UUID
    proposal_id: UUID
    scope: Literal["coordinator", "team_mentor"]
    recipient_id: UUID
    actions: list[CoordinatorAction]
    reason: str
    status: Literal["offered", "active", "revoked", "expired", "stale"]
    expires_at: datetime
    version: int
    allowed_actions: list[str]


class RouteCalendar(LobbyModel):
    planned_start: Instant | None
    planned_end: Instant | None
    deadline: Instant | None
    work_intervals: Intervals


class RouteChange(LobbyModel):
    task_id: UUID
    expected_version: Version
    assignee_membership_id: UUID | None = None
    additional_assignee_membership_ids: Annotated[list[UUID], Field(max_length=49)] | None = None
    depends_on: Annotated[list[UUID], Field(max_length=99)] | None = None
    contract_revision_ids: Annotated[list[UUID], Field(max_length=100)] | None = None
    calendar: RouteCalendar | None = None


class GovernanceRouteReplan(LobbyModel):
    field: Literal["route"]
    expected_revision: Version
    expected_basis: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    source_blocker_id: UUID | None = None
    changes: Annotated[list[RouteChange], Field(max_length=100)]
    reservations: Annotated[list[Reservation], Field(max_length=60)] | None = None
    reason: Reason
