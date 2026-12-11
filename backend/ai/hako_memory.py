"""Personal consent and provenance rules without storage or model access."""

import hashlib
import json
import re
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from backend.ai.hako_context import restricted_text
from backend.ai.hako_conversation import Member, SourceRef, Thread, ThreadKind

_MEMORY_RESTRICTED = re.compile(r'(?i)"password"\s*:|\[конфиденциально\]')


def restricted_memory_text(text: str) -> bool:
    return restricted_text(text) or _MEMORY_RESTRICTED.search(text) is not None


class KnowledgeKind(StrEnum):
    CONFIRMED = "confirmed"
    CLAIM = "claim"
    HYPOTHESIS = "hypothesis"
    DRAFT = "draft"
    HISTORICAL = "historical"


class KnowledgeArea(StrEnum):
    CANONICAL_PROJECT = "canonical_project"
    PERSONAL = "personal"
    DIALOGUE = "dialogue"
    TASK_CONTEXT = "task_context"
    DECISION_HISTORY = "decision_history"
    SERVICE_SIGNAL = "service_signal"


@dataclass(frozen=True, slots=True)
class Provenance:
    source: SourceRef
    recorded_at: datetime
    author_id: UUID | None = None

    def __post_init__(self) -> None:
        if self.recorded_at.utcoffset() is None:
            raise ValueError("Provenance requires a time with an offset.")


@dataclass(frozen=True, slots=True)
class Knowledge:
    """The canonical area points to the original record without copying its body."""

    scope: Thread
    area: KnowledgeArea
    kind: KnowledgeKind
    provenance: Provenance
    text: str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if self.scope.project_id != self.provenance.source.project_id:
            raise ValueError("Provenance must belong to this project.")
        if self.area is KnowledgeArea.PERSONAL and self.scope.kind is not ThreadKind.PRIVATE:
            raise ValueError("Personal knowledge must have a private scope.")
        if self.area in {KnowledgeArea.CANONICAL_PROJECT, KnowledgeArea.SERVICE_SIGNAL}:
            if self.text is not None:
                raise ValueError("This area carries only a source reference.")
        if self.area is KnowledgeArea.CANONICAL_PROJECT and self.kind not in {
            KnowledgeKind.CONFIRMED,
            KnowledgeKind.HISTORICAL,
        }:
            raise ValueError("Canonical references require a confirmed or historical source.")

    @property
    def current_fact(self) -> bool:
        return self.kind is KnowledgeKind.CONFIRMED


class Retention(StrEnum):
    UNKNOWN = "unknown"
    STABLE_PERSONAL = "stable_personal"
    TEMPORARY = "temporary"
    RESTRICTED = "restricted"


class ConsentState(StrEnum):
    PENDING = "pending"
    DEFERRED = "deferred"
    REFUSED = "refused"
    CONSENTED = "consented"
    DELETED = "deleted"
    SUPERSEDED = "superseded"


@dataclass(frozen=True, slots=True)
class ConsentTarget:
    memory_id: UUID
    version: int
    digest: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class PersonalMemory:
    id: UUID
    version: int
    knowledge: Knowledge = field(repr=False)
    retention: Retention
    state: ConsentState = ConsentState.PENDING
    decided_at: datetime | None = None

    def __post_init__(self) -> None:
        if self.knowledge.area is not KnowledgeArea.PERSONAL or self.version < 1:
            raise ValueError("Only versioned personal information can be proposed here.")
        text = self.knowledge.text
        if (
            self.retention is not Retention.STABLE_PERSONAL
            or not text
            or not text.strip()
            or restricted_memory_text(text)
        ):
            raise ValueError("This material is ineligible for durable personal memory.")
        if (self.state is ConsentState.PENDING) != (self.decided_at is None):
            raise ValueError("A state change requires a recorded time.")
        if self.decided_at is not None and (
            self.decided_at.utcoffset() is None
            or self.decided_at < self.knowledge.provenance.recorded_at
        ):
            raise ValueError("A decision needs a valid time after the source.")

    @property
    def target(self) -> ConsentTarget:
        scope, provenance = self.knowledge.scope, self.knowledge.provenance
        bound = json.dumps(
            [
                str(scope.project_id),
                str(scope.subject_id),
                self.knowledge.kind,
                str(provenance.source.object_id),
                provenance.source.version,
                provenance.recorded_at.isoformat(),
                str(provenance.author_id),
                self.knowledge.text,
            ],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        return ConsentTarget(self.id, self.version, hashlib.sha256(bound.encode()).hexdigest())

    def _owner(self, actor: Member) -> None:
        scope = self.knowledge.scope
        if actor.project_id != scope.project_id or actor.membership_id != scope.subject_id:
            raise PermissionError("Only the corresponding person can access this memory.")

    def preview_for(self, actor: Member) -> Knowledge | None:
        self._owner(actor)
        return (
            None
            if self.state in {ConsentState.DELETED, ConsentState.SUPERSEDED}
            else self.knowledge
        )

    def durable_for(self, actor: Member) -> Knowledge | None:
        self._owner(actor)
        return self.knowledge if self.state is ConsentState.CONSENTED else None

    def decide(
        self, actor: Member, target: ConsentTarget, state: ConsentState, at: datetime
    ) -> "PersonalMemory":
        self._owner(actor)
        if target != self.target:
            raise ValueError("The decision does not apply to this content and version.")
        if state is ConsentState.DELETED:
            if self.state in {ConsentState.DELETED, ConsentState.SUPERSEDED}:
                raise ValueError("This memory revision is no longer active.")
        elif self.state not in {ConsentState.PENDING, ConsentState.DEFERRED} or state not in {
            ConsentState.CONSENTED,
            ConsentState.REFUSED,
            ConsentState.DEFERRED,
        }:
            raise ValueError("This consent transition is not allowed.")
        if at.utcoffset() is None or (self.decided_at is not None and at < self.decided_at):
            raise ValueError("Decision time must not move backwards.")
        return replace(self, state=state, decided_at=at)

    def revise(
        self, actor: Member, target: ConsentTarget, knowledge: Knowledge, at: datetime
    ) -> tuple["PersonalMemory", "PersonalMemory"]:
        """Return the superseded revision and a new pending one for atomic persistence later."""
        self._owner(actor)
        if target != self.target or knowledge.scope != self.knowledge.scope:
            raise ValueError("Revision must match the existing content and owner.")
        if self.state in {ConsentState.DELETED, ConsentState.SUPERSEDED}:
            raise ValueError("This memory revision is no longer active.")
        if (knowledge.text, knowledge.kind) == (self.knowledge.text, self.knowledge.kind):
            raise ValueError("A revised claim needs changed content.")
        if at.utcoffset() is None or (self.decided_at is not None and at < self.decided_at):
            raise ValueError("Revision time must not move backwards.")
        return (
            replace(self, state=ConsentState.SUPERSEDED, decided_at=at),
            PersonalMemory(self.id, self.version + 1, knowledge, self.retention),
        )
