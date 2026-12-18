"""Retire live work at the same commit as the human outcome or archival decision."""

from uuid import uuid4

from backend.services import sync_publish

# Explicit administration, moderation, data control and late outcome recording remain possible.
WORK_DECISIONS = frozenset(
    {
        "responsibility",
        "requirements",
        "concept",
        "roles",
        "roles_reconfirm",
        "passport",
        "architecture",
        "plan",
        "replan",
        "practice_window",
        "declare_readiness",
        "defense_format",
        "submit_project",
        "finalize_project",
    }
)


def retire(conn, project, now, decision, *, archived=False):
    from backend.services import package_delivery, practice, work_support

    conn.execute(
        """UPDATE ai_jobs SET state='stale',error_code='context_changed',finished_at=?,
           lease_until=NULL,attempt_token=NULL
           WHERE project_id=? AND state IN ('queued','running')""",
        (now, project),
    )
    pending = conn.execute(
        """SELECT id,kind FROM governance_proposals
           WHERE project_id=? AND status='pending' AND id<>?""",
        (project, decision),
    ).fetchall()
    conn.executemany(
        "UPDATE governance_proposals SET status='stale',version=version+1 WHERE id=?",
        [(p,) for p, k in pending if archived or k in WORK_DECISIONS],
    )
    people = sync_publish.roster(conn, project)
    questions = conn.execute(
        """UPDATE chat_mini_questions SET state='canceled',version=version+1,snooze_until=NULL
           WHERE project_id=? AND state IN ('pending','snoozed')
           RETURNING member_id,membership_epoch""",
        (project,),
    ).fetchall()
    for member, epoch in {tuple(row) for row in questions}:
        if member in people and people[member][2] == epoch:
            sync_publish.publish(
                conn,
                project,
                sync_publish.personal(member),
                "chat_changed",
                None,
                None,
                None,
                str(uuid4()),
                sync_publish.stamp(),
            )
    schema = conn.execute("PRAGMA user_version").fetchone()[0]
    if schema >= 44:
        conn.execute("DELETE FROM mentor_overviews WHERE project_id=?", (project,))
    if schema >= 36:
        conn.execute(
            """UPDATE discussion_proposals SET state='stale',version=version+1
               WHERE project_id=? AND state='pending' AND is_hako=1""",
            (project,),
        )
    if schema >= 37:
        conn.execute("DELETE FROM work_review_schedule WHERE project_id=?", (project,))
        work_support.refresh(conn, project, now)
        practice.refresh(conn, project, now)
        package_delivery.refresh(conn, project, now)
        from backend.database.store import encode
        from backend.services.sync_publish import SCHEDULED_ALERTS

        removed = conn.execute(
            """DELETE FROM notifications WHERE project_id=? AND kind IN
                (SELECT value FROM json_each(?)) RETURNING membership_id""",
            (project, encode(sorted(SCHEDULED_ALERTS))),
        ).fetchall()
        conn.execute("DELETE FROM addressed_access WHERE project_id=?", (project,))
        for member in {r[0] for r in removed} & people.keys():
            sync_publish.publish(
                conn,
                project,
                sync_publish.personal(member),
                "notifications_changed",
                None,
                None,
                None,
                str(uuid4()),
                sync_publish.stamp(),
            )
