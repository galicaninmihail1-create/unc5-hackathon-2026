"""Exact private quotations with recipient-period grants and online revocation."""

import hashlib
from sqlite3 import Connection
from uuid import uuid4

from backend.services import conversations, discussions
from backend.services.errors import DomainError, not_found


def _digest(body: str) -> str:
    return hashlib.sha256(body.encode()).hexdigest()


def share(
    conn: Connection,
    project: str,
    actor: str,
    group: str,
    key: str,
    *,
    source_id: str,
    start: int,
    end: int,
    selected: str,
    recipients: set[str],
    explicit: bool,
    purpose: str,
    expected_roster_version: int,
    now: int,
) -> str:
    member, _, epoch = discussions._actor(conn, project, actor)
    discussion, period = discussions._access(conn, project, group, member)
    _, private = conversations._spaces(conn, project, actor)
    source = conn.execute(
        """SELECT body FROM chat_messages WHERE thread_id=? AND id=? AND sequence>?
           AND author_kind='participant' AND author_id=?""",
        (private.thread_id, source_id, private.floor, member),
    ).fetchone()
    if source is None:
        raise not_found("Сообщение")
    if explicit is not True or purpose not in {"display", "summary"} or not recipients:
        raise DomainError(
            "explicit_consent_required", "Подтвердите текст, цель и получателей.", 422
        )
    body = source["body"]
    if not 0 <= start < end <= len(body) or body[start:end] != selected:
        raise DomainError("version_conflict", "Текст фрагмента изменился.")
    digest, earlier = discussions._command(
        conn,
        project,
        member,
        "share_excerpt",
        key,
        [
            group,
            period["id"],
            source_id,
            _digest(body),
            start,
            end,
            purpose,
            sorted(recipients),
            expected_roster_version,
        ],
    )
    if earlier:
        prior = conn.execute(
            "SELECT 1 FROM discussion_excerpt_grants WHERE id=? AND revoked_at IS NULL", (earlier,)
        ).fetchone()
        if not prior:
            raise not_found("Фрагмент")
        return earlier
    if discussion["state"] != "active" or period["ceiling"] is not None:
        raise DomainError("discussion_read_only", "Обсуждение доступно только для чтения.")
    periods = discussions._periods(conn, project, group)
    candidates = {m: p["id"] for m, p in periods.items() if p["ceiling"] is None}
    if (
        expected_roster_version != discussion["roster_version"]
        or not recipients <= candidates.keys()
    ):
        raise DomainError("version_conflict", "Допуски получателей изменились.")
    grant = str(uuid4())
    conn.execute(
        """INSERT INTO discussion_excerpt_grants
           (id,project_id,discussion_id,author_id,author_epoch,author_period_id,source_thread_id,
            source_id,source_digest,start_offset,end_offset,purpose,created_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            grant,
            project,
            group,
            member,
            epoch,
            period["id"],
            private.thread_id,
            source_id,
            _digest(body),
            start,
            end,
            purpose,
            now,
        ),
    )
    conn.executemany(
        "INSERT INTO discussion_excerpt_recipients VALUES (?,?)",
        [(grant, candidates[target]) for target in recipients],
    )
    discussions._remember(conn, project, member, "share_excerpt", key, digest, grant)
    discussions._event(conn, project, recipients, now)
    return grant


def allowed_excerpt(conn: Connection, project: str, group: str, grant: str, period_id: str) -> dict:
    item = conn.execute(
        """SELECT g.*,m.body FROM discussion_excerpt_grants g
           JOIN discussion_excerpt_recipients r ON r.grant_id=g.id
           JOIN chat_messages m ON m.thread_id=g.source_thread_id AND m.id=g.source_id
           JOIN chat_threads t ON t.id=m.thread_id AND t.project_id=g.project_id
                AND t.owner_id=g.author_id AND t.kind='private'
           JOIN chat_admissions c ON c.membership_id=g.author_id AND m.sequence>c.private_floor
           JOIN discussion_periods a ON a.id=g.author_period_id AND a.member_id=g.author_id
                AND a.discussion_id=g.discussion_id AND a.membership_epoch=g.author_epoch
           WHERE g.id=? AND g.discussion_id=? AND g.project_id=? AND r.period_id=?
             AND g.revoked_at IS NULL AND m.author_kind='participant' AND m.author_id=g.author_id
             AND a.ended_reason IS NULL AND g.end_offset<=length(m.body)
             AND NOT EXISTS (
                 SELECT 1 FROM discussion_excerpt_recipients all_r
                 LEFT JOIN discussion_periods recipient ON recipient.id=all_r.period_id
                   AND recipient.discussion_id=g.discussion_id AND recipient.ended_reason IS NULL
                 LEFT JOIN project_memberships pm ON pm.id=recipient.member_id
                   AND pm.state='active' AND pm.role IN ('member','teamlead')
                 LEFT JOIN sync_membership_epochs e ON e.membership_id=pm.id
                 WHERE all_r.grant_id=g.id AND (
                    pm.id IS NULL OR coalesce(e.version,0)<>recipient.membership_epoch)
             )""",
        (grant, group, project, period_id),
    ).fetchone()
    if (
        item is None
        or discussions._team(conn, project).get(item["author_id"]) != item["author_epoch"]
        or _digest(item["body"]) != item["source_digest"]
    ):
        raise not_found("Фрагмент")
    return {
        "id": grant,
        "body": item["body"][item["start_offset"] : item["end_offset"]],
        "purpose": item["purpose"],
    }


def revoke(
    conn: Connection,
    project: str,
    actor: str,
    grant: str,
    key: str,
    *,
    expected_version: int,
    now: int,
) -> None:
    member, _, _ = discussions._actor(conn, project, actor)
    item = conn.execute(
        "SELECT * FROM discussion_excerpt_grants WHERE id=? AND project_id=? AND author_id=?",
        (grant, project, member),
    ).fetchone()
    if item is None:
        raise not_found("Фрагмент")
    digest, earlier = discussions._command(
        conn, project, member, "revoke_excerpt", key, [grant, expected_version]
    )
    if earlier:
        return
    if item["version"] != expected_version or item["revoked_at"] is not None:
        raise DomainError("version_conflict", "Разрешение изменилось.")
    withdraw_grant(conn, project, item["discussion_id"], grant, now)
    discussions._remember(conn, project, member, "revoke_excerpt", key, digest, grant)


def withdraw_grant(conn: Connection, project: str, group: str, grant: str, now: int) -> None:
    """Retire an authorized excerpt before its personal source disappears."""
    conn.execute(
        "UPDATE discussion_excerpt_grants SET revoked_at=?,version=version+1 "
        "WHERE id=? AND revoked_at IS NULL",
        (now, grant),
    )
    recipients = set(
        row[0]
        for row in conn.execute(
            "SELECT period_id FROM discussion_excerpt_recipients WHERE grant_id=?", (grant,)
        )
    )
    if conn.execute("PRAGMA user_version").fetchone()[0] >= 36:
        conn.execute(
            """UPDATE ai_jobs SET state='stale',error_code='context_changed',
                      attempt_token=NULL,lease_until=NULL,finished_at=coalesce(finished_at,?)
               WHERE project_id=? AND id IN (
                 SELECT job_id FROM discussion_answer_jobs WHERE thread_id=?)
                 AND state IN ('queued','running','succeeded')
                 AND EXISTS (SELECT 1 FROM json_each(input,'$.guide.excerpt_ids') WHERE value=?)""",
            (now, project, group, grant),
        )
    periods = discussions._periods(conn, project, group)
    discussions._event(conn, project, (m for m, p in periods.items() if p["id"] in recipients), now)


def read(conn: Connection, project: str, actor: str, group: str, grant: str) -> dict:
    member, _, _ = discussions._actor(conn, project, actor)
    _, period = discussions._access(conn, project, group, member)
    return allowed_excerpt(conn, project, group, grant, period["id"])
