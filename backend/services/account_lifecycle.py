"""Transactional logical deletion with redacted shared authorship and a restore ledger."""

from sqlite3 import Connection

from backend.database.guests import is_guest
from backend.database.store import Repository
from backend.services.memberships import end_member


def transfer_impact(conn: Connection, actor: str) -> list[dict]:
    return [
        {"project_id": project, "transfer_ownership": bool(owner), "transfer_lead": bool(lead)}
        for project, owner, lead in conn.execute(
            """SELECT p.id,
                      coalesce(g.owner_id, leader.user_id)=?,
                      leader.user_id=?
               FROM projects p
               JOIN project_memberships leader ON leader.project_id=p.id
                 AND leader.role='teamlead' AND leader.state='active'
               LEFT JOIN project_governance g ON g.project_id=p.id
               WHERE coalesce(g.owner_id, leader.user_id)=? OR leader.user_id=?
               ORDER BY p.id""",
            (actor, actor, actor, actor),
        )
    ]


def _seal(conn: Connection, project: str, at: int) -> None:
    conn.execute(
        "INSERT INTO project_sealed_archives VALUES (?,?) ON CONFLICT(project_id) DO NOTHING",
        (project, at),
    )
    conn.execute("DELETE FROM project_governance WHERE project_id=?", (project,))
    conn.execute(
        "UPDATE project_memberships SET role='member' WHERE project_id=? AND role='teamlead'",
        (project,),
    )
    conn.execute(
        "UPDATE invitations SET revoked_at=? WHERE project_id=? AND revoked_at IS NULL",
        (at, project),
    )
    conn.execute(
        """UPDATE governance_delegations SET revoked_at=?,version=version+1
           WHERE project_id=? AND revoked_at IS NULL""",
        (at, project),
    )
    conn.execute(
        """UPDATE governance_proposals SET status='stale',version=version+1
           WHERE project_id=? AND status='pending'""",
        (project,),
    )
    conn.execute(
        """UPDATE ai_jobs SET state='stale', error_code='context_changed', finished_at=?,
           lease_until=NULL, attempt_token=NULL
           WHERE project_id=? AND state IN ('queued','running')""",
        (at, project),
    )


def erase(repo: Repository, actor: str, at: int) -> None:
    conn = repo.connection
    conn.execute(
        """INSERT INTO account_tombstones VALUES (?,?)
           ON CONFLICT(user_id) DO UPDATE SET deleted_at=min(deleted_at,excluded.deleted_at)""",
        (actor, at),
    )
    if not conn.execute("SELECT 1 FROM users WHERE id=?", (actor,)).fetchone():
        return
    if is_guest(conn, actor):
        conn.execute("DELETE FROM guest_identities WHERE user_id=?", (actor,))
    conn.execute("DELETE FROM sessions WHERE user_id=?", (actor,))
    conn.execute("DELETE FROM avatar_profiles WHERE user_id=?", (actor,))
    conn.execute("DELETE FROM notification_settings WHERE user_id=?", (actor,))
    conn.execute("DELETE FROM notification_clock WHERE user_id=?", (actor,))
    conn.execute(
        "UPDATE users SET username=?,display_name='Удалённый участник',password_hash='' WHERE id=?",
        ("!deleted:" + actor, actor),
    )
    conn.execute(
        "UPDATE invitations SET revoked_at=? WHERE author_id=? AND revoked_at IS NULL",
        (at, actor),
    )
    conn.execute("DELETE FROM external_processing_consents WHERE actor_id=?", (actor,))
    conn.execute(
        """UPDATE governance_proposals SET status='stale',version=version+1
           WHERE author_id=? AND status='pending'""",
        (actor,),
    )
    # Preserve accounting for a call that might already have left the local worker.
    conn.execute(
        """UPDATE ai_jobs SET state='stale', error_code='context_changed', finished_at=?,
           lease_until=NULL, attempt_token=NULL
           WHERE actor_id=? AND state IN ('queued','running')""",
        (at, actor),
    )
    if conn.execute("PRAGMA user_version").fetchone()[0] >= 33:
        conn.execute(
            "UPDATE ai_usage SET job_id=NULL,charged_actor_id=NULL WHERE charged_actor_id=?",
            (actor,),
        )
    for item in transfer_impact(conn, actor):
        _seal(conn, item["project_id"], at)

    members = conn.execute(
        "SELECT id,project_id,state FROM project_memberships WHERE user_id=?",
        (actor,),
    ).fetchall()
    for member, project, before in members:
        end_member(repo, project, actor, member, before, "left", "membership_left", at)
        _clear_private(conn, project, member, at)


def _clear_private(conn: Connection, project: str, member: str, at: int) -> None:
    params = (project, member)
    conn.execute("DELETE FROM skill_profiles WHERE membership_id=?", (member,))
    conn.execute("DELETE FROM work_focus WHERE membership_id=?", (member,))
    conn.execute("DELETE FROM notifications WHERE project_id=? AND membership_id=?", params)
    conn.execute("DELETE FROM notification_sources WHERE membership_id=?", (member,))
    if conn.execute("PRAGMA user_version").fetchone()[0] >= 37:
        conn.execute("DELETE FROM support_actions WHERE project_id=? AND member_id=?", params)
        conn.execute("DELETE FROM work_support WHERE project_id=? AND member_id=?", params)
        conn.execute(
            """UPDATE work_support SET contact=NULL,contact_state='stale',advice=NULL,
                     version=version+1 WHERE project_id=?
                     AND json_extract(contact,'$[0]')=?""",
            params,
        )
        conn.execute("DELETE FROM addressed_access WHERE project_id=? AND member_id=?", params)
    if conn.execute("PRAGMA user_version").fetchone()[0] >= 39:
        conn.execute("DELETE FROM presentation_choice WHERE member_id=?", (member,))
        conn.execute("DELETE FROM package_receipts WHERE project_id=? AND member_id=?", params)
    if conn.execute("PRAGMA user_version").fetchone()[0] >= 38:
        conn.execute("DELETE FROM direction_profiles WHERE member_id=?", (member,))
        conn.execute("DELETE FROM practice_actions WHERE project_id=? AND member_id=?", params)
        conn.execute("DELETE FROM practice_sessions WHERE project_id=? AND member_id=?", params)
        conn.execute(
            """UPDATE practice_sessions SET specialist=NULL, specialist_reply=NULL,
                      version=version+1 WHERE project_id=? AND json_extract(specialist,'$[0]')=?""",
            params,
        )
    conn.execute("DELETE FROM hako_tool_profiles WHERE member_id=?", (member,))
    conn.execute("DELETE FROM hako_diagnostic_attempts WHERE project_id=? AND member_id=?", params)
    conn.execute("DELETE FROM personal_data_exports WHERE project_id=? AND member_id=?", params)
    conn.execute("DELETE FROM personal_data_transfers WHERE project_id=? AND member_id=?", params)
    conn.execute("DELETE FROM mentor_questions WHERE project_id=? AND asker_id=?", params)
    conn.execute(
        """DELETE FROM defense_records WHERE project_id=? AND member_id=? AND scope='private'""",
        params,
    )
    conn.execute(
        """UPDATE governance_delegations SET revoked_at=?,version=version+1
           WHERE project_id=? AND recipient_id=? AND revoked_at IS NULL""",
        (at, *params),
    )
    conn.execute(
        """DELETE FROM ai_jobs WHERE id IN (
             SELECT l.job_id FROM chat_answer_jobs l
             JOIN chat_threads t ON t.id=l.thread_id
             WHERE t.project_id=? AND t.owner_id=?
           )""",
        params,
    )
    if conn.execute("PRAGMA user_version").fetchone()[0] >= 36:
        conn.execute(
            """DELETE FROM ai_jobs WHERE id IN (SELECT job_id FROM discussion_answer_jobs
               WHERE project_id=? AND member_id=?)""",
            params,
        )
    conn.execute("DELETE FROM chat_threads WHERE project_id=? AND owner_id=?", params)
