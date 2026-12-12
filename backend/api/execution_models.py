"""Typed commands and read models for the working task lifecycle."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from backend.api.lobby_models import LobbyModel, Version
from backend.api.verification_models import CriticalHumanReview

WorkflowStatus = Literal["todo", "in_progress", "review", "done", "deferred", "canceled"]
PlanTaskStatus = Literal["todo", "in_progress", "blocked", "review", "done", "deferred", "canceled"]
ManualBlockerKind = Literal["technical", "coordination", "external", "other"]
Action = Literal[
    "start",
    "defer",
    "cancel",
    "restore",
    "submit_for_review",
    "request_changes",
    "complete",
    "reopen",
]
Reason = Annotated[str, Field(min_length=1, max_length=1000)]


class TransitionWrite(LobbyModel):
    expected_version: Version
    action: Action
    reason: Reason | None = None
    result_id: UUID | None = None
    result_version: Version | None = None
    review_id: UUID | None = None
    critical_review: CriticalHumanReview | None = None


class BlockerWrite(LobbyModel):
    expected_version: Version
    kind: ManualBlockerKind
    description: Reason
    circumstance: (
        Literal[
            "contradiction",
            "repeated_failure",
            "missing_information",
            "specialist_needed",
            "dependency_change",
            "requirement_risk",
            "deadline_risk",
            "integration_risk",
            "tool_exhausted",
            "service_unavailable",
            "person_unavailable",
            "security_risk",
        ]
        | None
    ) = None
    related_task_id: UUID | None = None


class ResolveBlocker(LobbyModel):
    expected_version: Version
    reason: Reason


class ProblemObservation(LobbyModel):
    expected_version: Version
    observation: Reason
    relationship: Literal["same_episode", "confirmed_recurrence", "corrected_resolution"]


class ProblemEpisode(LobbyModel):
    episode_id: UUID
    canonical_id: UUID
    previous_id: UUID | None
    resolved: bool


class TaskBlocker(LobbyModel):
    id: UUID
    task_id: UUID
    kind: Literal[
        "technical",
        "coordination",
        "external",
        "other",
        "dependency",
        "assignment",
        "plan_review",
        "technical_context",
    ]
    source: Literal["manual", "server"]
    description: str
    related_task_id: UUID | None = None
    prerequisite_status: PlanTaskStatus | None = None
    author_id: UUID | None
    created_at: datetime | None
    state: Literal["active", "resolved"]
    resolved_by: UUID | None = None
    resolved_at: datetime | None = None
    resolution: str | None = None


class HistoryLink(LobbyModel):
    kind: Literal[
        "blocker",
        "membership",
        "dependent_task",
        "related_task",
        "result",
        "evidence",
        "review",
        "critical_review",
    ]
    id: UUID


class TaskHistoryEntry(LobbyModel):
    kind: str
    actor_id: UUID
    at: datetime
    version: Version
    previous_status: PlanTaskStatus | None = None
    new_status: PlanTaskStatus | None = None
    previous_work_status: WorkflowStatus | None = None
    new_work_status: WorkflowStatus | None = None
    reason: str | None = None
    links: list[HistoryLink] = Field(default_factory=list)


class TaskExecution(LobbyModel):
    work_status: WorkflowStatus
    previous_work_status: WorkflowStatus | None = None
    restore_to_work_status: WorkflowStatus | None = None
    status_reason: str | None = None
    blockers: list[TaskBlocker]
    downstream_task_ids: list[UUID]
    dependency_review_required: bool


class ActionAvailability(LobbyModel):
    allowed: bool
    code: str | None = None
