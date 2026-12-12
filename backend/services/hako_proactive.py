"""Deterministic deadline review and addressed delivery through the project inbox."""

from datetime import UTC, datetime
from time import time
from uuid import NAMESPACE_URL, uuid4, uuid5

from backend.config import Settings
from backend.database.defense import project_completed
from backend.database.governance import own_project
from backend.database.store import Database, encode
from backend.services import defense, practice, sync_publish, work_review, work_support
from backend.services.launch import event_data

CRITICAL_WINDOW_SECONDS = 15 * 60
FOLLOW_UP_SECONDS = 15 * 60


def scan(database: Database, settings: Settings, *, now: int | None = None) -> None:
    tick = int(time()) if now is None else now
    lead = settings.hako_defense_audit_lead_seconds
    with database.transaction() as repo:
        if repo.connection.execute("PRAGMA user_version").fetchone()[0] < 29:
            return
        projects = repo.connection.execute(
            """SELECT id FROM projects
               WHERE coalesce(json_extract(data,'$.project_kind'),'hackathon')<>'own'
                 AND (
                    unixepoch(json_extract(data,'$.event.submission_deadline')) BETWEEN ? AND ?
                    OR unixepoch(json_extract(data,'$.event.defense_at')) BETWEEN ? AND ?
                 )
               UNION SELECT project_id FROM plan_versions WHERE state='approved'
               UNION SELECT q.project_id FROM chat_mini_questions q
                   JOIN chat_messages m ON m.id=q.question_id
                   WHERE q.scenario IN ('critical_blocker','work_blocker')
                     AND q.state IN ('pending','snoozed')
                     AND unixepoch(m.created_at)<=?
               UNION SELECT project_id FROM notifications WHERE kind IN
                   ('defense_review_due','defense_critical_risk','critical_blocker_reminder')
               ORDER BY 1""",
            (tick, tick + lead, tick, tick + lead, tick - FOLLOW_UP_SECONDS),
        ).fetchall()
    for (project,) in projects:
        with database.transaction(write=True) as repo:
            conn = repo.connection
            people = sync_publish.roster(conn, project)
            completed = project_completed(conn, project)
            _refresh_defense_notice(conn, project, tick, lead, people, completed)
            _refresh_blocker_notices(conn, project, tick, people, completed)
            work_support.refresh(conn, project, tick)
            practice.refresh(conn, project, tick)
            work_review.scan(conn, project, tick, settings)


def review_critical_change(conn, project, now, lead):
    _refresh_defense_notice(
        conn,
        project,
        now,
        lead,
        sync_publish.roster(conn, project),
        project_completed(conn, project),
    )


def _refresh_defense_notice(conn, project, now, lead, people, completed):
    leader = next((member for member, info in people.items() if info[1] == "teamlead"), None)
    active_event = None
    at = datetime.fromtimestamp(now, UTC).isoformat()
    if leader and not completed and not own_project(conn, project):
        event = event_data(conn, project)
        due = []
        for phase, field in (("submission", "submission_deadline"), ("defense", "defense_at")):
            value = event.get(field)
            if value:
                remaining = datetime.fromisoformat(value).timestamp() - now
                if 0 < remaining <= lead:
                    due.append((remaining, phase, value))
        if due:
            remaining, phase, value = min(due)
            review = defense.audit(conn, project, people[leader][0], now)
            blockers = sorted(item["task_id"] for item in review["critical_blockers"])
            critical = bool(blockers) and remaining <= CRITICAL_WINDOW_SECONDS
            kind = "defense_critical_risk" if critical else "defense_review_due"
            active_event = str(
                uuid5(
                    NAMESPACE_URL,
                    encode(
                        [
                            project,
                            phase,
                            value,
                            kind,
                            leader,
                            people[leader][2],
                            blockers,
                            review["unconfirmed_mandatory_requirements"],
                            review["confirmed_readiness"],
                        ]
                    ),
                )
            )
            sync_publish.addressed_notice(
                conn,
                project,
                leader,
                people[leader],
                active_event,
                kind,
                "critical" if critical else "warning",
                at,
                affected=blockers if critical else (),
            )
    discarded = conn.execute(
        """DELETE FROM notifications
           WHERE project_id=? AND kind IN ('defense_review_due','defense_critical_risk')
             AND event_id IS NOT ? RETURNING membership_id""",
        (project, active_event),
    ).fetchall()
    _invalidate(conn, project, people, discarded, at)


def _refresh_blocker_notices(conn, project, now, people, completed):
    from backend.services.hako_mini import _active_blocker

    at = datetime.fromtimestamp(now, UTC).isoformat()
    rows = (
        ()
        if completed
        else conn.execute(
            """SELECT q.member_id,q.membership_epoch,q.task_id,q.source_blocker_id,
                  q.question_id,q.version
           FROM chat_mini_questions q JOIN chat_messages m ON m.id=q.question_id
           WHERE q.project_id=?
             AND q.scenario IN ('critical_blocker','work_blocker','diagnostic_retry')
             AND q.source_blocker_id IS NOT NULL
             AND (q.state='pending' OR q.state='snoozed' AND unixepoch(q.snooze_until)<=?)
             AND unixepoch(m.created_at)<=?""",
            (project, now, now - FOLLOW_UP_SECONDS),
        ).fetchall()
    )
    active = set()
    for member, epoch, task, blocker, question, version in rows:
        recipient = people.get(member)
        if (
            not recipient
            or recipient[2] != epoch
            or not _active_blocker(conn, project, task, member, blocker)
            or (
                conn.execute("PRAGMA user_version").fetchone()[0] >= 37
                and conn.execute(
                    "SELECT 1 FROM work_support WHERE question_id=? AND closed_at IS NOT NULL",
                    (question,),
                ).fetchone()
            )
        ):
            continue
        event = str(
            uuid5(NAMESPACE_URL, encode([project, member, epoch, blocker, question, version]))
        )
        active.add(event)
        sync_publish.addressed_notice(
            conn,
            project,
            member,
            recipient,
            event,
            "critical_blocker_reminder",
            "warning",
            at,
            task_id=task,
        )
    discarded = conn.execute(
        """DELETE FROM notifications WHERE project_id=? AND kind='critical_blocker_reminder'
           AND NOT EXISTS (SELECT 1 FROM json_each(?) WHERE value=notifications.event_id)
           RETURNING membership_id""",
        (project, encode(sorted(active))),
    ).fetchall()
    _invalidate(conn, project, people, discarded, at)


def _invalidate(conn, project, people, discarded, at):
    for member in {row[0] for row in discarded}:
        if member in people:
            sync_publish.publish(
                conn,
                project,
                sync_publish.personal(member),
                "notifications_changed",
                None,
                None,
                None,
                str(uuid4()),
                at,
            )
