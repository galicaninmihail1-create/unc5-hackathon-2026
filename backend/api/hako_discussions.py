"""Public session-bound routes for discussions and private mini-dialogues."""

from contextlib import contextmanager
from datetime import UTC, datetime
from time import time
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from pydantic import Field, StrictBool, StringConstraints, field_validator, model_validator

from backend.api.auth import Auth, CookieToken, CurrentUser, require_csrf
from backend.api.conversations import ChatWrite, DialogueJob
from backend.api.hako import Jobs, Key
from backend.api.hako_memory import prevent_caching
from backend.api.lobby_models import LobbyModel, Version
from backend.api.models import ExplicitConfirmation
from backend.api.planning import ERRORS, require_project_member
from backend.api.sync_models import Cursor
from backend.services import (
    conversations,
    discussion_dialogue,
    discussion_excerpts,
    discussion_results,
    discussions,
    hako_mini,
    sync_feed,
)
from backend.services.errors import DomainError

router = APIRouter(
    prefix="/projects/{project_id}",
    tags=["discussions", "mini-dialogues"],
    responses=ERRORS,
    dependencies=[Depends(require_project_member), Depends(prevent_caching), Depends(require_csrf)],
)
Limit = Annotated[int, Query(ge=1, le=50)]
Offset = Annotated[int, Query(ge=0, le=2**31 - 1)]


@contextmanager
def _session(auth, user, token, *, write=False):
    with auth.database.transaction(write=write) as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        yield repo.connection


class GroupView(LobbyModel):
    group_id: UUID
    problem_id: UUID
    version: int | None
    status: Literal["active", "archived", "restricted"]
    admission_id: UUID
    hold: bool | None
    allowed_actions: list[str]


class GroupProposalBody(LobbyModel):
    problem_id: UUID
    invitee_ids: Annotated[set[UUID], Field(min_length=1, max_length=50)]
    intent: Literal["propose", "propose_and_join"] = "propose"


class DiscussionIntakeReceipt(LobbyModel):
    status: Literal["received"] = "received"
    request_ref: str | None = None


class ProposalProblem(LobbyModel):
    id: UUID
    task_id: UUID
    canonical_id: UUID
    kind: str
    description: str


class ProposalView(LobbyModel):
    id: UUID
    origin: Literal["participant", "hako"] = "participant"
    kind: Literal["create", "join", "close", "reopen"]
    state: Literal["pending", "accepted", "canceled", "expired", "stale"]
    version: int
    expires_at: datetime
    decision: Literal["accept", "refuse", "defer", "withdraw"] | None
    decision_version: int
    discussion_id: UUID | None
    problem: ProposalProblem | None
    proposed_member_ids: list[UUID]
    request_ref: str | None
    allowed_decisions: list[Literal["accept", "refuse", "defer", "withdraw"]]


class DecisionWrite(LobbyModel):
    semantic_version: Version
    expected_decision_version: Version
    action: Literal["accept", "refuse", "defer", "withdraw"]


class VersionWrite(LobbyModel):
    expected_roster_version: Version


class InviteWrite(VersionWrite):
    member_id: UUID


class PeriodWrite(LobbyModel):
    expected_period: UUID


class RemoveWrite(PeriodWrite):
    target_id: UUID
    basis: Literal["safety", "communication", "responsibility_change"]
    reason: Annotated[str, Field(min_length=1, max_length=1000)]
    responsibility_decision_id: UUID | None = None

    @model_validator(mode="after")
    def check_responsibility(self):
        if (self.basis == "responsibility_change") != (self.responsibility_decision_id is not None):
            raise ValueError("Для смены ответственности укажите утверждённое решение.")
        return self


class GroupMessageWrite(LobbyModel):
    body: Annotated[str, Field(min_length=1, max_length=4000)]
    reply_to: UUID | None = None
    expected_period: UUID


class MessageReceipt(LobbyModel):
    id: UUID


class GroupMessage(LobbyModel):
    id: UUID
    author_id: UUID | None
    author_kind: Literal["participant", "hako"] = "participant"
    body: str
    created_at: datetime
    reply_to: UUID | None


class GroupHistory(LobbyModel):
    messages: list[GroupMessage]
    next_cursor: str | None


MiniCommand = Literal["read", "snooze", "resume", "refuse", "cancel", "answer"]


class MiniOption(LobbyModel):
    option_id: str
    text: str


class MiniView(LobbyModel):
    question_id: UUID
    thread_id: UUID
    task_id: UUID
    scenario: Literal[
        "task_follow_up",
        "defense_format",
        "optional_practice",
        "critical_blocker",
        "work_blocker",
        "diagnostic_retry",
    ]
    state: Literal["pending", "snoozed", "answered", "refused", "canceled", "stale"]
    version: int
    read_at: datetime | None
    snooze_until: datetime | None
    answer_id: UUID | None
    allowed_actions: list[MiniCommand] = Field(default_factory=list)
    options: list[MiniOption] = Field(default_factory=list)


class MiniStart(LobbyModel):
    task_id: UUID
    expected_source_version: Version


class MiniPractice(MiniStart):
    explicit_consent: ExplicitConfirmation

    @field_validator("explicit_consent", mode="before")
    @classmethod
    def explicit(cls, value):
        if value is not True:
            raise ValueError("Подтвердите желание попробовать упражнение.")
        return value


class MiniAction(LobbyModel):
    action: MiniCommand
    expected_state_version: Version
    option_id: Annotated[str, Field(min_length=1, max_length=32)] | None = None
    until: datetime | None = None
    body: str | None = None


@router.get("/discussions", response_model=list[GroupView])
def groups(
    project_id: UUID,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
    limit: Limit = 30,
    offset: Offset = 0,
) -> list:
    with _session(auth, user, token) as conn:
        return discussions.list_groups(conn, str(project_id), user.id, limit, offset)


@router.get("/discussions/{group_id}", response_model=GroupView)
def group(project_id: UUID, group_id: UUID, user: CurrentUser, token: CookieToken, auth: Auth):
    with _session(auth, user, token) as conn:
        return discussions.group_view(conn, str(project_id), user.id, str(group_id))


@router.get("/discussion-proposals", response_model=list[ProposalView])
def proposals(
    project_id: UUID,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
    limit: Limit = 30,
    offset: Offset = 0,
) -> list:
    with _session(auth, user, token) as conn:
        return discussions.list_proposals(
            conn, str(project_id), user.id, int(time()), limit, offset
        )


def _submit(auth, user, token, project_id, body, key, *, reopen):
    with _session(auth, user, token, write=True) as conn:
        receipt = discussions.propose(
            conn,
            str(project_id),
            user.id,
            str(body.problem_id),
            {str(member) for member in body.invitee_ids},
            key,
            join_self=body.intent == "propose_and_join",
            reopen=reopen,
            now=int(time()),
        )
    return DiscussionIntakeReceipt(request_ref=discussions.request_ref(receipt))


@router.post("/discussion-proposals", response_model=DiscussionIntakeReceipt, status_code=202)
def propose(
    project_id: UUID,
    body: GroupProposalBody,
    key: Key,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
):
    return _submit(auth, user, token, project_id, body, key, reopen=False)


@router.post(
    "/discussion-reopen-proposals", response_model=DiscussionIntakeReceipt, status_code=202
)
def reopen(
    project_id: UUID,
    body: GroupProposalBody,
    key: Key,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
):
    return _submit(auth, user, token, project_id, body, key, reopen=True)


@router.get("/discussion-proposals/{proposal_id}", response_model=ProposalView)
def proposal(
    project_id: UUID,
    proposal_id: UUID,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
):
    with _session(auth, user, token) as conn:
        return discussions.invitation(conn, str(project_id), user.id, str(proposal_id), int(time()))


@router.post("/discussion-proposals/{proposal_id}/decisions", response_model=ProposalView)
def decide(
    project_id: UUID,
    proposal_id: UUID,
    body: DecisionWrite,
    key: Key,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
):
    with _session(auth, user, token, write=True) as conn:
        return discussions.decide(
            conn,
            str(project_id),
            user.id,
            str(proposal_id),
            key,
            decision=body.action,
            expected_version=body.semantic_version,
            expected_decision_version=body.expected_decision_version,
            now=int(time()),
        )


@router.delete("/discussion-proposals/{proposal_id}", status_code=204)
def cancel(
    project_id: UUID,
    proposal_id: UUID,
    expected_version: Annotated[int, Query(ge=1)],
    key: Key,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
):
    with _session(auth, user, token, write=True) as conn:
        discussions.cancel_proposal(
            conn,
            str(project_id),
            user.id,
            str(proposal_id),
            key,
            expected_version=expected_version,
            now=int(time()),
        )
    return Response(status_code=204)


@router.post(
    "/discussions/{group_id}/invitations", response_model=DiscussionIntakeReceipt, status_code=202
)
def invite(
    project_id: UUID,
    group_id: UUID,
    body: InviteWrite,
    key: Key,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
):
    with _session(auth, user, token, write=True) as conn:
        discussions.propose_change(
            conn,
            str(project_id),
            user.id,
            str(group_id),
            key,
            kind="join",
            expected_roster_version=body.expected_roster_version,
            target=str(body.member_id),
            now=int(time()),
        )
    return DiscussionIntakeReceipt()


@router.post(
    "/discussions/{group_id}/close-proposals", response_model=ProposalView, status_code=201
)
def propose_close(
    project_id: UUID,
    group_id: UUID,
    body: VersionWrite,
    key: Key,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
):
    now = int(time())
    with _session(auth, user, token, write=True) as conn:
        project = str(project_id)
        proposal_id = discussions.propose_change(
            conn,
            project,
            user.id,
            str(group_id),
            key,
            kind="close",
            expected_roster_version=body.expected_roster_version,
            now=now,
        )
        return discussions.invitation(conn, project, user.id, proposal_id, now)


@router.post("/discussions/{group_id}/departures", status_code=204)
def leave(
    project_id: UUID,
    group_id: UUID,
    body: PeriodWrite,
    key: Key,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
):
    with _session(auth, user, token, write=True) as conn:
        discussions.leave_or_remove(
            conn,
            str(project_id),
            user.id,
            str(group_id),
            key,
            expected_period=str(body.expected_period),
            now=int(time()),
        )
    return Response(status_code=204)


@router.post("/discussions/{group_id}/removals", status_code=204)
def remove(
    project_id: UUID,
    group_id: UUID,
    body: RemoveWrite,
    key: Key,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
):
    with _session(auth, user, token, write=True) as conn:
        discussions.leave_or_remove(
            conn,
            str(project_id),
            user.id,
            str(group_id),
            key,
            target=str(body.target_id),
            reason=f"{body.basis}: {body.reason}",
            basis=body.basis,
            decision=str(body.responsibility_decision_id)
            if body.responsibility_decision_id
            else None,
            expected_period=str(body.expected_period),
            now=int(time()),
        )
    return Response(status_code=204)


@router.get("/discussions/{group_id}/messages", response_model=GroupHistory)
def history(
    project_id: UUID,
    group_id: UUID,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
    cursor: Cursor | None = None,
    limit: Limit = 30,
):
    with _session(auth, user, token) as conn:
        return discussions.history_page(
            conn,
            str(project_id),
            user.id,
            str(group_id),
            cursor=cursor,
            limit=limit,
        )


@router.post("/discussions/{group_id}/messages", response_model=MessageReceipt, status_code=201)
def write(
    project_id: UUID,
    group_id: UUID,
    body: GroupMessageWrite,
    key: Key,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
):
    with _session(auth, user, token, write=True) as conn:
        message = discussions.append(
            conn,
            str(project_id),
            user.id,
            str(group_id),
            key,
            body.body,
            expected_period=str(body.expected_period),
            now=int(time()),
            reply_to=str(body.reply_to) if body.reply_to else None,
        )
        return {"id": message}


class GroupAnswerWrite(LobbyModel):
    expected_period: UUID


@router.post(
    "/discussions/{group_id}/messages/{message_id}/answer",
    response_model=DialogueJob,
    status_code=202,
)
def request_group_answer(
    project_id: UUID,
    group_id: UUID,
    message_id: UUID,
    body: GroupAnswerWrite,
    key: Key,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
    jobs: Jobs,
):
    with _session(auth, user, token, write=True) as conn:
        return jobs.request_dialogue(
            conn,
            str(project_id),
            user.id,
            str(group_id),
            str(message_id),
            key,
            group_period=str(body.expected_period),
        )


@router.get("/discussions/{group_id}/answers/{job_id}", response_model=DialogueJob)
def group_answer(
    project_id: UUID,
    group_id: UUID,
    job_id: UUID,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
    jobs: Jobs,
):
    with _session(auth, user, token) as conn:
        return jobs.dialogue_state(
            conn, str(project_id), user.id, str(group_id), str(job_id), group=True
        )


@router.post("/discussions/{group_id}/answers/{job_id}/cancel", response_model=DialogueJob)
def cancel_group_answer(
    project_id: UUID,
    group_id: UUID,
    job_id: UUID,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
    jobs: Jobs,
):
    with _session(auth, user, token, write=True) as conn:
        return jobs.dialogue_state(
            conn, str(project_id), user.id, str(group_id), str(job_id), group=True, cancel=True
        )


@router.get("/mini-dialogues", response_model=list[MiniView])
def questions(
    project_id: UUID,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
    limit: Limit = 30,
    offset: Offset = 0,
):
    with _session(auth, user, token) as conn:
        return hako_mini.list_questions(conn, str(project_id), user.id, limit, offset)


@router.post("/mini-dialogues", response_model=MiniView, status_code=201)
def start_mini(
    project_id: UUID,
    body: MiniStart,
    key: Key,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
):
    with _session(auth, user, token, write=True) as conn:
        return hako_mini.open_for_task(
            conn,
            str(project_id),
            user.id,
            body.task_id,
            body.expected_source_version,
            now=datetime.now(UTC),
            command_key=key,
        )


@router.post("/mini-dialogues/practice", response_model=MiniView, status_code=201)
def start_practice(
    project_id: UUID,
    body: MiniPractice,
    key: Key,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
):
    with _session(auth, user, token, write=True) as conn:
        return hako_mini.open_for_task(
            conn,
            str(project_id),
            user.id,
            body.task_id,
            body.expected_source_version,
            scenario="optional_practice",
            now=datetime.now(UTC),
            command_key=key,
        )


@router.post("/mini-dialogues/{question_id}/actions", response_model=MiniView)
def mini_action(
    project_id: UUID,
    question_id: UUID,
    body: MiniAction,
    key: Key,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
):
    with _session(auth, user, token, write=True) as conn:
        project = str(project_id)
        question = str(question_id)
        if body.action == "answer":
            current = hako_mini.get(conn, project, user.id, question)
            if (body.body is None) == (body.option_id is None) or body.until is not None:
                raise DomainError("invalid_mini_answer", "Укажите ответ или один вариант.", 422)
            text = (
                hako_mini.option_text(current["scenario"], body.option_id)
                if body.option_id is not None
                else body.body
            )
            try:
                draft = ChatWrite(body=text, reply_to=question_id, task_id=current["task_id"])
            except ValueError:
                raise DomainError(
                    "invalid_mini_answer", "Укажите корректный текст ответа.", 422
                ) from None
            previous = current["version"] - int(current["state"] == "answered")
            if previous != body.expected_state_version:
                raise DomainError("version_conflict", "Состояние вопроса изменилось.")
            conversations.append(conn, project, user.id, current["thread_id"], draft, key)
            return hako_mini.get(conn, project, user.id, question)
        if body.body is not None or body.option_id is not None:
            raise DomainError("invalid_mini_action", "Текст или вариант допустимы для ответа.", 422)
        return hako_mini.act(
            conn,
            project,
            user.id,
            question,
            key,
            action=body.action,
            expected_version=body.expected_state_version,
            until=body.until,
            now=datetime.now(UTC),
        )


class GroupMemberView(LobbyModel):
    membership_id: UUID
    admission_id: UUID | None


@router.get("/discussions/{group_id}/members", response_model=list[GroupMemberView])
def members(project_id: UUID, group_id: UUID, user: CurrentUser, token: CookieToken, auth: Auth):
    with _session(auth, user, token) as conn:
        return discussions.active_roster(conn, str(project_id), user.id, str(group_id))


class ExcerptWrite(VersionWrite):
    source_id: UUID
    start: Version
    end: Version
    selected: Annotated[
        str, StringConstraints(strip_whitespace=False, min_length=1, max_length=4000)
    ]
    recipient_ids: Annotated[set[UUID], Field(min_length=1, max_length=50)]
    purpose: Literal["display", "summary"]
    explicit_authorization: StrictBool


class ExcerptView(LobbyModel):
    id: UUID
    body: str
    purpose: Literal["display", "summary"]


class RevokeExcerpt(LobbyModel):
    expected_version: Version


class ResultSource(LobbyModel):
    kind: Literal["message", "excerpt"]
    id: UUID


class SummaryWrite(VersionWrite):
    body: Annotated[str, Field(min_length=1, max_length=4000)]
    recipient_ids: Annotated[set[UUID], Field(min_length=1, max_length=50)]
    sources: Annotated[list[ResultSource], Field(min_length=1, max_length=32)]
    supersedes: UUID | None = None


class SummaryView(LobbyModel):
    id: UUID
    author_id: UUID
    body: str
    supersedes: UUID | None
    created_at: datetime


@router.post("/discussions/{group_id}/excerpts", response_model=MessageReceipt, status_code=201)
def share_excerpt(
    project_id: UUID,
    group_id: UUID,
    body: ExcerptWrite,
    key: Key,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
):
    with _session(auth, user, token, write=True) as conn:
        return {
            "id": discussion_excerpts.share(
                conn,
                str(project_id),
                user.id,
                str(group_id),
                key,
                source_id=str(body.source_id),
                start=body.start,
                end=body.end,
                selected=body.selected,
                recipients={str(item) for item in body.recipient_ids},
                explicit=body.explicit_authorization,
                purpose=body.purpose,
                expected_roster_version=body.expected_roster_version,
                now=int(time()),
            )
        }


@router.get("/discussions/{group_id}/excerpts/{excerpt_id}", response_model=ExcerptView)
def excerpt(
    project_id: UUID,
    group_id: UUID,
    excerpt_id: UUID,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
):
    with _session(auth, user, token) as conn:
        return discussion_excerpts.read(
            conn, str(project_id), user.id, str(group_id), str(excerpt_id)
        )


@router.post("/shared-excerpts/{excerpt_id}/revocations", status_code=204)
def revoke_excerpt(
    project_id: UUID,
    excerpt_id: UUID,
    body: RevokeExcerpt,
    key: Key,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
):
    with _session(auth, user, token, write=True) as conn:
        discussion_excerpts.revoke(
            conn,
            str(project_id),
            user.id,
            str(excerpt_id),
            key,
            expected_version=body.expected_version,
            now=int(time()),
        )
    return Response(status_code=204)


@router.post("/discussions/{group_id}/results", response_model=SummaryView, status_code=201)
def publish_summary(
    project_id: UUID,
    group_id: UUID,
    body: SummaryWrite,
    key: Key,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
):
    with _session(auth, user, token, write=True) as conn:
        project, group = str(project_id), str(group_id)
        item = discussion_results.publish(
            conn,
            project,
            user.id,
            group,
            key,
            body=body.body,
            recipients={str(item) for item in body.recipient_ids},
            sources={(item.kind, str(item.id)) for item in body.sources},
            expected_roster_version=body.expected_roster_version,
            now=int(time()),
            supersedes=str(body.supersedes) if body.supersedes else None,
        )
        return discussion_results.read(conn, project, user.id, group, item)


@router.get("/discussions/{group_id}/results/{result_id}", response_model=SummaryView)
def summary(
    project_id: UUID,
    group_id: UUID,
    result_id: UUID,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
):
    with _session(auth, user, token) as conn:
        return discussion_results.read(
            conn, str(project_id), user.id, str(group_id), str(result_id)
        )


class ReviseDiscussionProposal(LobbyModel):
    expected_version: Annotated[int, Field(ge=1)]
    invitee_ids: Annotated[set[UUID], Field(min_length=1, max_length=50)]
    intent: Literal["propose", "propose_and_join"] = "propose"


@router.patch("/discussion-proposals/{proposal_id}", response_model=ProposalView)
def revise(
    project_id: UUID,
    proposal_id: UUID,
    body: ReviseDiscussionProposal,
    key: Key,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
):
    with _session(auth, user, token, write=True) as conn:
        return discussions.revise_proposal(
            conn,
            str(project_id),
            user.id,
            str(proposal_id),
            key,
            expected_version=body.expected_version,
            invitees={str(item) for item in body.invitee_ids},
            join_self=body.intent == "propose_and_join",
            now=int(time()),
        )


class GroupIntroduction(LobbyModel):
    task_title: str
    task_status: str
    expected_result: str | None
    problem: str


@router.get("/discussions/{group_id}/introduction", response_model=GroupIntroduction)
def introduction(
    project_id: UUID, group_id: UUID, user: CurrentUser, token: CookieToken, auth: Auth
):
    with _session(auth, user, token) as conn:
        return discussion_dialogue.introduction(conn, str(project_id), user.id, str(group_id))


class GroupSummaryAnswerWrite(GroupAnswerWrite):
    excerpt_ids: Annotated[set[UUID], Field(min_length=1, max_length=32)]


@router.post(
    "/discussions/{group_id}/messages/{message_id}/summary-answer",
    response_model=DialogueJob,
    status_code=202,
)
def request_summary_answer(
    project_id: UUID,
    group_id: UUID,
    message_id: UUID,
    body: GroupSummaryAnswerWrite,
    key: Key,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
    jobs: Jobs,
):
    with _session(auth, user, token, write=True) as conn:
        return jobs.request_dialogue(
            conn,
            str(project_id),
            user.id,
            str(group_id),
            str(message_id),
            key,
            guide={
                "purpose": "discussion_summary",
                "excerpt_ids": sorted(map(str, body.excerpt_ids)),
            },
            group_period=str(body.expected_period),
        )


@router.get("/discussions/{group_id}/excerpts", response_model=list[ExcerptView])
def shared_fragments(
    project_id: UUID,
    group_id: UUID,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
    limit: Limit = 30,
    offset: Offset = 0,
):
    with _session(auth, user, token) as conn:
        return discussion_results.available(
            conn, str(project_id), user.id, str(group_id), limit, offset, excerpts=True
        )


@router.get("/discussions/{group_id}/results", response_model=list[SummaryView])
def available_summaries(
    project_id: UUID,
    group_id: UUID,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
    limit: Limit = 30,
    offset: Offset = 0,
):
    with _session(auth, user, token) as conn:
        return discussion_results.available(
            conn, str(project_id), user.id, str(group_id), limit, offset
        )
