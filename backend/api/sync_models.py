"""Typed HTTP snapshots, polling, focus and internal notifications."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from backend.api.lobby_models import LobbyModel, Version
from backend.api.work_models import WorkState

Cursor = Annotated[str, Field(min_length=1, max_length=1024)]
SettingsFrequency = Literal["individual", "grouped"]
Visibility = Literal["team", "mentor", "personal"]


class ProjectEvent(LobbyModel):
    id: UUID
    project_id: UUID
    kind: str
    schema_version: Literal[1] = 1
    occurred_at: datetime
    actor_id: UUID | None
    source: Literal["participant", "server"]
    object_id: str | None
    object_version: int | None
    visibility: Visibility
    areas: list[
        Literal[
            "lobby",
            "work",
            "world",
            "progress",
            "technical",
            "hako",
            "notifications",
            "chat",
            "memory",
        ]
    ]


class EventPage(LobbyModel):
    events: list[ProjectEvent]
    cursor: str | None
    has_more: bool
    resync_required: bool
    reason: Literal["snapshot_required", "cursor_invalid", "cursor_expired", "scope_changed"] | None


class FocusWrite(LobbyModel):
    expected_version: Version
    task_id: UUID | None


class SnapshotAccess(LobbyModel):
    membership_id: UUID
    role: Literal["teamlead", "member", "mentor"]
    can_manage_project: bool
    can_publish_focus: bool


class RequirementSummary(LobbyModel):
    revision_id: UUID | None
    total: int
    mandatory: int
    confirmed_mandatory: int


class TechnicalSummary(LobbyModel):
    approved: dict[str, int]
    draft: dict[str, int]


class SnapshotLobby(LobbyModel):
    version: int
    expected_participants: int | None
    active_participants: int
    pending_participants: int | None
    team_confirmation: Literal["unconfirmed", "confirmed", "needs_review"]


class Snapshot(LobbyModel):
    project_id: UUID
    schema_version: Literal[1] = 1
    server_time: datetime
    cursor: str
    access: SnapshotAccess
    lobby: SnapshotLobby
    work: WorkState
    requirements: RequirementSummary | None
    technical: TechnicalSummary | None
    notifications_unread: int


class NotificationBasis(LobbyModel):
    template: str
    affected_task_ids: list[UUID] = Field(default_factory=list)


class Notification(LobbyModel):
    id: UUID
    project_id: UUID
    event_id: UUID
    kind: str
    severity: Literal["info", "warning", "high", "critical"]
    object_id: str | None
    task_id: UUID | None
    basis: NotificationBasis
    created_at: datetime
    updated_at: datetime
    read_at: datetime | None
    event_count: int
    availability: Literal["available"] = "available"
    message: str


class NotificationPage(LobbyModel):
    items: list[Notification]
    unread_count: int
    next_after: str | None
    read_through: str


class UnreadCount(LobbyModel):
    unread_count: int


class MarkRead(LobbyModel):
    read_through: Cursor


class MarkedRead(LobbyModel):
    marked_count: int


class NotificationSettings(LobbyModel):
    disabled_types: Annotated[list[str], Field(max_length=50)] = Field(default_factory=list)
    frequency: SettingsFrequency = "grouped"
    version: int


class NotificationSettingsWrite(LobbyModel):
    disabled_types: Annotated[list[str], Field(max_length=50)] = Field(default_factory=list)
    frequency: SettingsFrequency = "grouped"
    expected_version: Version


class DecisionSummary(LobbyModel):
    id: UUID
    kind: str
    actor_id: UUID
    occurred_at: datetime
    object_id: str | None
    source_path: str
