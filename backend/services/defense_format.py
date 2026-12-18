"""An explicit format and consenting speakers through the existing governance decision."""

import json
from datetime import UTC, datetime
from uuid import UUID

from backend.ai.hako_context import check_material, select_fields
from backend.database.defense import project_completed
from backend.database.planning import plan_version
from backend.services import governance_policy as policy
from backend.services.errors import DomainError
from backend.services.launch import event_data
from backend.services.work_support import digest


def _last(conn, project):
    return conn.execute(
        """SELECT id,payload,basis FROM governance_proposals
           WHERE project_id=? AND kind='defense_format' AND status='accepted'
           ORDER BY rowid DESC LIMIT 1""",
        (project,),
    ).fetchone()


def _choices(conn, project):
    if conn.execute("PRAGMA user_version").fetchone()[0] < 39:
        return {}
    return {
        member: [epoch, version]
        for member, epoch, version in conn.execute(
            """SELECT c.member_id,c.epoch,c.version FROM presentation_choice c
               JOIN project_memberships m ON m.id=c.member_id
               LEFT JOIN sync_membership_epochs e ON e.membership_id=m.id
               WHERE m.project_id=? AND m.state='active' AND m.role IN ('member','teamlead')
                 AND c.epoch=coalesce(e.version,0) AND c.willing=1 ORDER BY m.id""",
            (project,),
        )
    }


def _schedule(conn, project):
    row = conn.execute(
        "SELECT json_extract(data,'$.event_version') FROM projects WHERE id=?", (project,)
    ).fetchone()
    return [
        row[0] if row else None,
        select_fields(
            event_data(conn, project),
            ("submission_deadline", "defense_at", "post_submission_preparation", "constraints"),
        ),
    ]


def _signature(conn, project, choices):
    previous = _last(conn, project)
    return digest(
        [
            _schedule(conn, project),
            policy.participants(conn, project),
            choices,
            previous[0] if previous else None,
        ]
    )


def source(conn, project, payload):
    if project_completed(conn, project):
        raise DomainError("project_completed", "Подготовка завершена.")
    choices = _choices(conn, project)
    if _signature(conn, project, choices) != payload["expected_basis"]:
        raise DomainError("version_conflict", "Условия выступления изменились.")
    ids = set(payload["speaker_ids"])
    if not ids <= choices.keys():
        raise DomainError("presentation_consent_required", "Укажите действующие согласия.")
    team = policy.participants(conn, project)
    if payload["format"] == "each" and ids != set(team):
        raise DomainError("presentation_consent_required", "Нужны согласия всех выступающих.")
    check_material(payload["instructions"])
    return {
        "basis": payload["expected_basis"],
        "schedule": _schedule(conn, project),
        "participants": team if payload["format"] == "each" else None,
        "choices": {who: choices[who] for who in sorted(ids)},
    }


def current(conn, project):
    unknown = {
        "status": "unknown",
        "decision_id": None,
        "format": None,
        "speaker_ids": [],
        "duration_minutes": None,
        "instructions": None,
    }
    previous = _last(conn, project)
    if not previous:
        return unknown
    selected = json.loads(previous[2])["source"]
    choices = _choices(conn, project)
    if (
        selected["schedule"] != _schedule(conn, project)
        or selected["participants"] is not None
        and selected["participants"] != policy.participants(conn, project)
        or any(choices.get(k) != v for k, v in selected["choices"].items())
    ):
        return unknown | {"status": "needs_review"}
    return (
        unknown
        | select_fields(
            json.loads(previous[1]), ("format", "speaker_ids", "duration_minutes", "instructions")
        )
        | {"status": "agreed", "decision_id": previous[0]}
    )


def facilitators(conn, project, now):
    state = policy.read(conn, project, now)
    # No coordinator can invent a delegation scope. Follow the shared proposal contract.
    return (
        set(policy.participants(conn, project))
        if policy.requires_collective(state, "defense_format")
        else {state.leader}
    )


def view(conn, project, actor, now):
    from backend.services import defense
    from backend.services.verification import verification_context

    member, role, _ = defense._actor(conn, project, actor, now)
    result = {
        "selection": current(conn, project),
        "basis": None,
        "candidates": [],
        "allowed_actions": [],
        "active_question_id": None,
    }
    if (
        role == "mentor"
        or project_completed(conn, project)
        or member not in facilitators(conn, project, now)
    ):
        return result
    choices = _choices(conn, project)
    work = verification_context(conn, project)
    evidence = defense._projection(conn, project, work)["results"]
    candidates = []
    for speaker in sorted(choices):
        tasks = [
            t["id"]
            for t in work[2].values()
            if speaker == t["assignee_membership_id"]
            or speaker in t["additional_assignee_membership_ids"]
        ]
        candidates.append(
            {
                "member_id": speaker,
                "assigned_task_ids": tasks,
                "confirmed_result_ids": [r["result_id"] for r in evidence if r["task_id"] in tasks],
            }
        )
    result.update(
        basis=_signature(conn, project, choices),
        candidates=candidates,
        allowed_actions=["propose"] if choices else [],
    )
    latest = _question_version(conn, project, member, now)
    if latest:
        question = conn.execute(
            """SELECT q.question_id FROM chat_mini_questions q
               LEFT JOIN sync_membership_epochs e ON e.membership_id=q.member_id
               WHERE q.project_id=? AND q.member_id=? AND q.membership_epoch=coalesce(e.version,0)
               AND q.source_version=? AND q.scenario='defense_format'
               AND q.state IN ('pending','snoozed')
               ORDER BY q.rowid DESC LIMIT 1""",
            (project, member, latest),
        ).fetchone()
        result["active_question_id"] = question[0] if question else None
    return result


def _question_version(conn, project, member, now):
    if project_completed(conn, project) or current(conn, project)["status"] == "agreed":
        return None
    plan = plan_version(conn, project, state="approved")
    event = event_data(conn, project)
    if not plan or not event.get("defense_at") or member not in facilitators(conn, project, now):
        return None
    state = policy.read(conn, project, now)
    previous = _last(conn, project)
    return int(
        digest(
            [
                _schedule(conn, project),
                plan["id"],
                state.mode,
                state.version,
                previous[0] if previous else None,
            ]
        )[:15],
        16,
    )


def question_current(conn, row, now):
    return row["source_version"] == _question_version(
        conn, row["project_id"], row["member_id"], now
    )


def ask(conn, project, people, now):
    from backend.services import hako_mini

    plan = plan_version(conn, project, state="approved")
    if not plan:
        return
    first = conn.execute(
        """SELECT p.task_id FROM plan_tasks p JOIN tasks t ON t.id=p.task_id
           WHERE p.project_id=? AND p.plan_id=? AND json_extract(t.data,'$.status')<>'canceled'
           ORDER BY json_extract(t.data,'$.integration') DESC,p.rowid LIMIT 1""",
        (project, plan["id"]),
    ).fetchone()
    if not first:
        return
    original = conn.row_factory
    try:
        for member in sorted(facilitators(conn, project, now)):
            if not (version := _question_version(conn, project, member, now)):
                continue
            hako_mini.open_for_task(
                conn,
                project,
                people[member][0],
                UUID(first[0]),
                plan["version"],
                scenario="defense_format",
                task_version=version,
                now=datetime.fromtimestamp(now, UTC),
            )
    finally:
        conn.row_factory = original


def retire(conn, project, people, now, *, ended=False):
    """Retire a stale question without erasing its private history."""
    from uuid import uuid4

    from backend.services import sync_publish

    rows = conn.execute(
        """SELECT question_id,member_id,membership_epoch,source_version FROM chat_mini_questions
        WHERE project_id=? AND scenario='defense_format' AND state IN ('pending','snoozed')""",
        (project,),
    ).fetchall()
    for question, person, epoch, version in rows:
        active = person in people and people[person][2] == epoch
        if not ended and active and version == _question_version(conn, project, person, now):
            continue
        conn.execute(
            """UPDATE chat_mini_questions SET state='canceled',snooze_until=NULL,version=version+1
               WHERE question_id=?""",
            (question,),
        )
        if active:
            sync_publish.publish(
                conn,
                project,
                sync_publish.personal(person),
                "chat_changed",
                None,
                None,
                None,
                str(uuid4()),
                sync_publish.stamp(),
            )


def changed(conn, project, now, *, shared: bool):
    from uuid import uuid4

    from backend.services import package_delivery, sync_publish

    people = sync_publish.roster(conn, project)
    if shared:
        retire(conn, project, people, now)
    channels = (
        {"team"} if shared else {sync_publish.personal(m) for m in facilitators(conn, project, now)}
    )
    for channel in channels:
        sync_publish.publish(
            conn,
            project,
            channel,
            "project_changed",
            None,
            None,
            None,
            str(uuid4()),
            sync_publish.stamp(),
        )
    package_delivery.refresh(conn, project, now)
