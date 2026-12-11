"""Pure conversation rules. Access evidence is supplied by a trusted server caller."""

from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StringConstraints


class ThreadKind(StrEnum):
    TEAM = "team"
    PRIVATE = "private"
    GROUP = "group"


@dataclass(frozen=True, slots=True)
class Thread:
    project_id: UUID
    kind: ThreadKind
    subject_id: UUID | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.kind, ThreadKind):
            raise ValueError("Unknown thread kind.")
        if (self.kind is ThreadKind.TEAM) != (self.subject_id is None):
            raise ValueError("A private thread needs an owner and a group needs its own ID.")

    @classmethod
    def private(cls, project_id: UUID, owner_id: UUID) -> "Thread":
        return cls(project_id, ThreadKind.PRIVATE, owner_id)


@dataclass(frozen=True, slots=True)
class Member:
    project_id: UUID
    membership_id: UUID


@dataclass(frozen=True, slots=True)
class SourceRef:
    project_id: UUID
    object_id: UUID
    version: int

    def __post_init__(self) -> None:
        if self.version < 1:
            raise ValueError("A source must identify a concrete revision.")


class MessageInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    body: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    task_id: UUID | None = None
    reply_to: UUID | None = None


class AuthorKind(StrEnum):
    PARTICIPANT = "participant"
    HAKO = "hako"


class MessagePurpose(StrEnum):
    CHAT = "chat"
    REHEARSAL = "rehearsal"
    INITIATIVE = "initiative"


@dataclass(frozen=True, slots=True)
class Message:
    id: UUID
    thread: Thread
    sequence: int
    created_at: datetime
    body: str = field(repr=False)
    author_kind: AuthorKind
    author_id: UUID | None = None
    task_id: UUID | None = None
    reply_to: UUID | None = None
    ai_job_id: UUID | None = None
    sources: tuple[SourceRef, ...] = ()
    purpose: MessagePurpose = MessagePurpose.CHAT

    def __post_init__(self) -> None:
        if self.sequence < 1 or self.created_at.utcoffset() is None or not self.body.strip():
            raise ValueError("A message needs sequence, zoned time and body.")
        if not isinstance(self.author_kind, AuthorKind):
            raise ValueError("Unknown author kind.")
        if self.author_kind is AuthorKind.PARTICIPANT:
            if self.author_id is None or self.ai_job_id is not None:
                raise ValueError("Participant author required without an AI job.")
            if self.thread.kind is ThreadKind.PRIVATE and self.author_id != self.thread.subject_id:
                raise PermissionError("Only the owner can author participant messages here.")
        elif self.author_id is not None:
            raise ValueError("Hako messages cannot impersonate a participant.")
        if not isinstance(self.purpose, MessagePurpose):
            raise ValueError("Unknown message purpose.")
        if self.purpose is not MessagePurpose.CHAT and self.thread.kind is not ThreadKind.PRIVATE:
            raise ValueError("Rehearsal and initiative messages belong to the personal history.")
        if self.purpose is MessagePurpose.INITIATIVE and self.author_kind is not AuthorKind.HAKO:
            raise ValueError("An initiative question must come from Hako.")
        if self.reply_to == self.id or any(
            source.project_id != self.thread.project_id for source in self.sources
        ):
            raise ValueError("Invalid message reference.")


def participant_message(
    draft: MessageInput,
    *,
    thread: Thread,
    author: Member,
    message_id: UUID,
    sequence: int,
    created_at: datetime,
    task: SourceRef | None = None,
    parent: Message | None = None,
    purpose: MessagePurpose = MessagePurpose.CHAT,
) -> Message:
    """Bind the input to a resolved author and same-scope references."""
    if author.project_id != thread.project_id:
        raise PermissionError("Author belongs to a different project.")
    if draft.task_id is not None and (
        task is None or task.object_id != draft.task_id or task.project_id != thread.project_id
    ):
        raise PermissionError("Task must be resolved within this project.")
    if draft.reply_to is not None and (
        parent is None
        or parent.id != draft.reply_to
        or parent.thread != thread
        or parent.sequence >= sequence
    ):
        raise PermissionError("Reply must refer to an earlier message in the same thread.")
    return Message(
        message_id,
        thread,
        sequence,
        created_at,
        draft.body,
        AuthorKind.PARTICIPANT,
        author.membership_id,
        draft.task_id,
        draft.reply_to,
        purpose=purpose,
    )


@dataclass(frozen=True, slots=True)
class ReadGrant:
    member: Member
    thread: Thread
    message_id: UUID | None = None


def can_read(message: Message, reader: Member, grant: ReadGrant | None = None) -> bool:
    thread = message.thread
    return (
        grant is not None
        and grant.member == reader
        and grant.thread == thread
        and reader.project_id == thread.project_id
        and (
            grant.message_id == message.id
            or (grant.message_id is None and thread.kind is not ThreadKind.GROUP)
        )
        and (thread.kind is not ThreadKind.PRIVATE or reader.membership_id == thread.subject_id)
    )


def team_text(message: Message, destination: Thread) -> str | None:
    """Only content already in this team discussion is available to its summary."""
    if destination.kind is not ThreadKind.PRIVATE and message.thread == destination:
        return message.body
    return None


@dataclass(frozen=True, slots=True)
class ExcerptConsent:
    author: Member
    message_id: UUID
    destination: Thread
    start: int
    end: int


def shared_excerpt(message: Message, destination: Thread, consent: ExcerptConsent) -> str:
    """Release one explicitly selected fragment to its exact destination."""
    if (
        message.thread.kind is not ThreadKind.PRIVATE
        or message.author_kind is not AuthorKind.PARTICIPANT
        or consent.author.project_id != message.thread.project_id
        or consent.author.membership_id != message.author_id
        or consent.message_id != message.id
        or consent.destination != destination
        or destination.kind is ThreadKind.PRIVATE
        or destination.project_id != message.thread.project_id
        or not 0 <= consent.start < consent.end <= len(message.body)
    ):
        raise PermissionError("No matching permission for this fragment.")
    return message.body[consent.start : consent.end]


class QuestionState(StrEnum):
    PENDING = "pending"
    ANSWERED = "answered"
    SNOOZED = "snoozed"
    STALE = "stale"


@dataclass(frozen=True, slots=True)
class MiniDialogue:
    question: Message = field(repr=False)
    state: QuestionState = QuestionState.PENDING
    answer_id: UUID | None = None

    def __post_init__(self) -> None:
        if (
            self.question.thread.kind is not ThreadKind.PRIVATE
            or self.question.purpose is not MessagePurpose.INITIATIVE
        ):
            raise ValueError("An initiative question belongs to the existing personal history.")
        if (self.state is QuestionState.ANSWERED) != (self.answer_id is not None):
            raise ValueError("Only an answered question has an answer reference.")

    @property
    def id(self) -> UUID:
        return self.question.id

    def collapse(self) -> "MiniDialogue":
        return self

    def snooze(self) -> "MiniDialogue":
        if self.state is not QuestionState.PENDING:
            raise ValueError("Only a pending question can be postponed.")
        return replace(self, state=QuestionState.SNOOZED)

    def resume(self) -> "MiniDialogue":
        if self.state is not QuestionState.SNOOZED:
            raise ValueError("Only a postponed question can be resumed.")
        return replace(self, state=QuestionState.PENDING)

    def expire(self) -> "MiniDialogue":
        if self.state in {QuestionState.PENDING, QuestionState.SNOOZED}:
            return replace(self, state=QuestionState.STALE)
        return self

    def answer(self, message: Message) -> "MiniDialogue":
        if self.state is QuestionState.ANSWERED and self.answer_id == message.id:
            return self
        if (
            self.state not in {QuestionState.PENDING, QuestionState.SNOOZED}
            or message.author_kind is not AuthorKind.PARTICIPANT
            or message.thread != self.question.thread
            or message.reply_to != self.id
            or message.sequence <= self.question.sequence
        ):
            raise ValueError("The answer must follow this question in the same personal history.")
        return replace(self, state=QuestionState.ANSWERED, answer_id=message.id)


class GroupState(StrEnum):
    ACTIVE = "active"
    WAITING = "waiting"
    ARCHIVED = "archived"


class GroupAction(StrEnum):
    CREATE = "create"
    ARCHIVE = "archive"


@dataclass(frozen=True, slots=True)
class GroupApproval:
    """Evidence from server-validated affirmative ballots for one version."""

    thread: Thread
    action: GroupAction
    version: int
    consenting_members: frozenset[Member]


@dataclass(frozen=True, slots=True)
class GroupDiscussion:
    thread: Thread
    members: frozenset[Member]
    issue_id: UUID | None = None
    task_id: UUID | None = None
    state: GroupState = GroupState.ACTIVE
    version: int = 1

    def __post_init__(self) -> None:
        if (
            self.thread.kind is not ThreadKind.GROUP
            or not self.members
            or any(member.project_id != self.thread.project_id for member in self.members)
        ):
            raise ValueError("A group needs a distinct team scope and same-project members.")

    @classmethod
    def from_hako(
        cls, thread: Thread, members: frozenset[Member], approval: GroupApproval | None
    ) -> "GroupDiscussion":
        if len(members) < 2 or approval != GroupApproval(thread, GroupAction.CREATE, 0, members):
            raise PermissionError("Creation requires two distinct consenting participants.")
        return cls(thread, members)

    def archive(self, approval: GroupApproval | None) -> "GroupDiscussion":
        if self.state is GroupState.ARCHIVED:
            raise ValueError("The discussion is already archived.")
        if approval != GroupApproval(self.thread, GroupAction.ARCHIVE, self.version, self.members):
            raise PermissionError("An explicit decision for this version is required.")
        return replace(self, state=GroupState.ARCHIVED, version=self.version + 1)
