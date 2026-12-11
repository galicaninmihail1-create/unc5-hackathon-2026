"""Offline portions of T06–T09. Persistence, real ACL, events and UI are out of scope."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from pydantic import ValidationError

from backend.ai.hako_conversation import (
    AuthorKind,
    ExcerptConsent,
    GroupAction,
    GroupApproval,
    GroupDiscussion,
    GroupState,
    Member,
    Message,
    MessageInput,
    MessagePurpose,
    MiniDialogue,
    QuestionState,
    ReadGrant,
    SourceRef,
    Thread,
    ThreadKind,
    can_read,
    participant_message,
    shared_excerpt,
    team_text,
)
from backend.ai.hako_core import PLANNED_OPERATIONS, compose_prompt
from backend.ai.hako_memory import (
    ConsentState,
    Knowledge,
    KnowledgeArea,
    KnowledgeKind,
    PersonalMemory,
    Provenance,
    Retention,
)

NOW = datetime(2026, 12, 11, tzinfo=UTC)


@pytest.fixture
def owner():
    return Member(uuid4(), uuid4())


def personal(owner):
    return Thread.private(owner.project_id, owner.membership_id)


def message(thread, author, *, draft=None, task=None, parent=None, sequence=1):
    return participant_message(
        draft or MessageInput(body="Synthetic private text"),
        thread=thread,
        author=author,
        message_id=uuid4(),
        sequence=sequence,
        created_at=NOW,
        task=task,
        parent=parent,
    )


def memory(owner, *, text="Prefer written instructions", retention=Retention.STABLE_PERSONAL):
    scope = personal(owner)
    knowledge = Knowledge(
        scope,
        KnowledgeArea.PERSONAL,
        KnowledgeKind.CLAIM,
        Provenance(SourceRef(owner.project_id, uuid4(), 1), NOW, owner.membership_id),
        text,
    )
    return PersonalMemory(uuid4(), 1, knowledge, retention)


def test_task_filter_and_reply_use_same_personal_history(owner):
    scope = personal(owner)
    question = Message(uuid4(), scope, 1, NOW, "A question", AuthorKind.HAKO)
    task = SourceRef(owner.project_id, uuid4(), 3)
    response = message(
        scope,
        owner,
        draft=MessageInput(body="Answer", task_id=task.object_id, reply_to=question.id),
        task=task,
        parent=question,
        sequence=2,
    )
    assert response.thread == question.thread == personal(owner)
    assert response.task_id == task.object_id and response.reply_to == question.id
    assert response.author_id == owner.membership_id
    assert scope != Thread(owner.project_id, ThreadKind.TEAM)
    assert scope != Thread(owner.project_id, ThreadKind.GROUP, uuid4())


@pytest.mark.parametrize(
    "field", ["author_id", "author_kind", "role", "project_id", "ai_job_id", "purpose"]
)
def test_message_input_rejects_spoofed_identity(field):
    with pytest.raises(ValidationError):
        MessageInput.model_validate({"body": "Legitimate text", field: "spoofed"})


def test_message_refs_reject_unresolved_task_and_cross_thread_reply(owner):
    scope = personal(owner)
    task = SourceRef(uuid4(), uuid4(), 2)
    with pytest.raises(PermissionError):
        message(scope, owner, draft=MessageInput(body="A", task_id=task.object_id), task=task)
    other_thread = Thread(owner.project_id, ThreadKind.TEAM)
    parent = message(other_thread, owner)
    with pytest.raises(PermissionError):
        message(
            scope,
            owner,
            draft=MessageInput(body="B", reply_to=parent.id),
            parent=parent,
            sequence=2,
        )


def test_private_reads_require_owner_even_with_forged_scope_grant(owner):
    scope = personal(owner)
    private = message(scope, owner)
    assert not can_read(private, owner)
    assert can_read(private, owner, ReadGrant(owner, scope))
    for reader in (Member(owner.project_id, uuid4()), Member(uuid4(), owner.membership_id)):
        assert not can_read(private, reader, ReadGrant(reader, scope))
        with pytest.raises(PermissionError):
            message(scope, reader)
    team = Thread(owner.project_id, ThreadKind.TEAM)
    assert team_text(private, team) is None
    own_team_message = message(team, owner)
    assert team_text(own_team_message, team) == own_team_message.body


def test_excerpt_consent_is_bound_to_author_message_range_and_destination(owner):
    private = message(personal(owner), owner)
    team = Thread(owner.project_id, ThreadKind.TEAM)
    grant = ExcerptConsent(owner, private.id, team, 0, 9)
    assert shared_excerpt(private, team, grant) == "Synthetic"
    for altered in (
        replace(grant, message_id=uuid4()),
        replace(grant, author=Member(owner.project_id, uuid4())),
        replace(grant, end=999),
        replace(grant, destination=Thread(owner.project_id, ThreadKind.GROUP, uuid4())),
    ):
        with pytest.raises(PermissionError):
            shared_excerpt(private, team, altered)


def test_mini_dialogue_keeps_question_identity_and_only_reply_answers(owner):
    question = Message(
        uuid4(),
        personal(owner),
        1,
        NOW,
        "Question",
        AuthorKind.HAKO,
        purpose=MessagePurpose.INITIATIVE,
    )
    pending = MiniDialogue(question)
    assert pending.collapse() is pending
    postponed = pending.snooze()
    assert postponed.id == pending.id and postponed.answer_id is None
    assert postponed.resume() == pending
    stale = postponed.expire()
    assert stale.state is QuestionState.STALE
    answer = message(
        question.thread,
        owner,
        draft=MessageInput(body="No", reply_to=question.id),
        parent=question,
        sequence=2,
    )
    with pytest.raises(ValueError):
        stale.answer(answer)
    answered = postponed.answer(answer)
    assert answered.state is QuestionState.ANSWERED and answered.answer_id == answer.id
    assert answered.answer(answer) is answered


def test_group_explicit_create_archive_and_message_scoped_grants(owner):
    group = Thread(owner.project_id, ThreadKind.GROUP, uuid4())
    one = frozenset({owner})
    members = one | {Member(owner.project_id, uuid4())}
    with pytest.raises(PermissionError):
        GroupDiscussion.from_hako(group, members, None)
    with pytest.raises(PermissionError):
        GroupDiscussion.from_hako(group, one, GroupApproval(group, GroupAction.CREATE, 0, one))
    with pytest.raises(PermissionError):
        GroupDiscussion.from_hako(group, members, GroupApproval(group, GroupAction.CREATE, 0, one))
    discussion = GroupDiscussion.from_hako(
        group, members, GroupApproval(group, GroupAction.CREATE, 0, members)
    )
    discussion = replace(discussion, issue_id=uuid4(), task_id=uuid4())
    with pytest.raises(PermissionError):
        discussion.archive(None)
    with pytest.raises(PermissionError):
        discussion.archive(GroupApproval(group, GroupAction.ARCHIVE, 0, members))
    with pytest.raises(PermissionError):
        discussion.archive(GroupApproval(group, GroupAction.ARCHIVE, 1, one))
    archived = discussion.archive(GroupApproval(group, GroupAction.ARCHIVE, 1, members))
    assert archived.state is GroupState.ARCHIVED
    assert (archived.issue_id, archived.task_id) == (discussion.issue_id, discussion.task_id)
    posted = message(group, owner)
    assert not can_read(posted, owner, ReadGrant(owner, group))
    assert can_read(posted, owner, ReadGrant(owner, group, posted.id))
    assert not can_read(posted, owner, ReadGrant(owner, group, uuid4()))


@pytest.mark.parametrize("state", [ConsentState.REFUSED, ConsentState.DEFERRED])
def test_silence_refusal_and_deferral_do_not_make_memory_durable(owner, state):
    proposal = memory(owner)
    assert proposal.preview_for(owner) == proposal.knowledge
    assert proposal.durable_for(owner) is None
    changed = proposal.decide(owner, proposal.target, state, NOW)
    assert changed.durable_for(owner) is None
    if state is ConsentState.REFUSED:
        with pytest.raises(ValueError):
            changed.decide(owner, changed.target, ConsentState.CONSENTED, NOW)


def test_consent_exact_content_revision_owner_and_deletion(owner):
    proposal = memory(owner)
    other = Member(owner.project_id, uuid4())
    for method in (proposal.preview_for, proposal.durable_for):
        with pytest.raises(PermissionError):
            method(other)
    with pytest.raises(PermissionError):
        proposal.decide(other, proposal.target, ConsentState.CONSENTED, NOW)
    different = replace(proposal, knowledge=replace(proposal.knowledge, text="Different"))
    with pytest.raises(ValueError):
        different.decide(owner, proposal.target, ConsentState.CONSENTED, NOW)

    accepted = proposal.decide(owner, proposal.target, ConsentState.CONSENTED, NOW)
    assert accepted.durable_for(owner) == proposal.knowledge
    superseded, revised = accepted.revise(owner, accepted.target, different.knowledge, NOW)
    assert superseded.preview_for(owner) is None
    assert revised.version == accepted.version + 1 and revised.durable_for(owner) is None
    with pytest.raises(ValueError):
        revised.decide(owner, accepted.target, ConsentState.CONSENTED, NOW)
    deleted = accepted.decide(
        owner, accepted.target, ConsentState.DELETED, NOW + timedelta(seconds=1)
    )
    assert deleted.preview_for(owner) is None and deleted.durable_for(owner) is None


@pytest.mark.parametrize(
    "retention", [Retention.TEMPORARY, Retention.UNKNOWN, Retention.RESTRICTED]
)
def test_ineligible_information_cannot_be_proposed(owner, retention):
    with pytest.raises(ValueError):
        memory(owner, retention=retention)


@pytest.mark.parametrize(
    "text", ["password=synthetic", '{"password":"synthetic"}', "[конфиденциально]"]
)
def test_recognized_sensitive_material_cannot_be_proposed(owner, text):
    with pytest.raises(ValueError):
        memory(owner, text=text)


def test_claim_history_and_current_fact_remain_distinct(owner):
    proposed = memory(owner).knowledge
    assert not proposed.current_fact
    historical = replace(proposed, kind=KnowledgeKind.HISTORICAL)
    assert historical.kind != proposed.kind and not historical.current_fact
    current = replace(proposed, kind=KnowledgeKind.CONFIRMED)
    assert current.current_fact
    with pytest.raises(ValueError):
        replace(current, area=KnowledgeArea.CANONICAL_PROJECT)
    pointer = replace(current, area=KnowledgeArea.CANONICAL_PROJECT, text=None)
    assert pointer.current_fact and pointer.provenance.source == current.provenance.source
    with pytest.raises(ValueError):
        PersonalMemory(uuid4(), 1, pointer, Retention.STABLE_PERSONAL)


def test_communication_types_do_not_activate_future_operations():
    assert "problem_diagnosis" in PLANNED_OPERATIONS
    with pytest.raises(ValueError, match="planned"):
        compose_prompt("problem_diagnosis", context="Synthetic input")


def test_rehearsal_is_part_of_the_private_history(owner):
    private = personal(owner)
    rehearsal = Message(
        uuid4(), private, 1, NOW, "Practice", AuthorKind.HAKO, purpose=MessagePurpose.REHEARSAL
    )
    assert rehearsal.thread == message(private, owner).thread
    with pytest.raises(ValueError):
        MiniDialogue(rehearsal)
    with pytest.raises(ValueError):
        replace(rehearsal, thread=Thread(owner.project_id, ThreadKind.TEAM))
