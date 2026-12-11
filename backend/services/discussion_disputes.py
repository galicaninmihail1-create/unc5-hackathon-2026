"""Bilateral appointment of an independent discussion reviewer."""

import hashlib
from sqlite3 import Connection, Row

from backend.database.store import encode
from backend.services import discussions
from backend.services.errors import DomainError, not_found


def _case(conn: Connection, project: str, user: str, dispute: str) -> Row:
    conn.row_factory = Row
    item = conn.execute(
        """SELECT d.*,author.user_id AS initiator,target.user_id AS subject,
                  r.candidate_id,r.proposed_by,r.version,r.party_approved,r.candidate_accepted,
                  r.verdict,r.candidate_epoch,c.user_id AS reviewer,c.state,c.role,
                  coalesce(e.version,0) AS epoch
           FROM discussion_moderation d
           JOIN project_memberships author ON author.id=d.author_id
           JOIN project_memberships target ON target.id=d.target_id
           LEFT JOIN discussion_dispute_reviews r ON r.dispute_id=d.id
           LEFT JOIN project_memberships c ON c.id=r.candidate_id
           LEFT JOIN sync_membership_epochs e ON e.membership_id=c.id
           WHERE d.id=? AND d.project_id=?""",
        (dispute, project),
    ).fetchone()
    if item is None or (
        user not in (item["initiator"], item["subject"]) and not _assigned(item, user)
    ):
        raise not_found("Разбор")
    return item


def _assigned(item: Row, user: str) -> bool:
    return (
        user == item["reviewer"]
        and item["state"] == "active"
        and item["candidate_epoch"] == item["epoch"]
    )


def _view(item: Row, user: str) -> dict:
    party = user in (item["initiator"], item["subject"])
    status = item["verdict"]
    if status is None:
        status = "open" if item["candidate_id"] is None else "appointment_pending"
        if item["candidate_accepted"] and item["party_approved"]:
            status = "under_review"
    actions = []
    if item["verdict"] is None:
        if party and item["candidate_id"] is None:
            actions.append("nominate")
        if party and not item["party_approved"] and item["proposed_by"] not in (None, user):
            actions.append("approve")
        if _assigned(item, user) and item["party_approved"]:
            actions.append("resolve" if item["candidate_accepted"] else "accept")
    return {
        "dispute_id": item["id"],
        "version": item["version"] or 0,
        "status": status,
        "hold": item["verdict"] != "justified",
        "allowed_actions": actions,
        "reason": item["reason"] if _assigned(item, user) and item["candidate_accepted"] else None,
    }


def list_for_user(conn: Connection, project: str, user: str, limit: int, offset: int) -> list:
    conn.row_factory = Row
    ids = conn.execute(
        """SELECT d.id FROM discussion_moderation d
           JOIN project_memberships a ON a.id=d.author_id
           JOIN project_memberships t ON t.id=d.target_id
           LEFT JOIN discussion_dispute_reviews r ON r.dispute_id=d.id
           LEFT JOIN project_memberships c ON c.id=r.candidate_id
           LEFT JOIN sync_membership_epochs e ON e.membership_id=c.id
           WHERE d.project_id=? AND (a.user_id=? OR t.user_id=? OR (
                 c.user_id=? AND c.state='active' AND r.candidate_epoch=coalesce(e.version,0)))
           ORDER BY d.rowid DESC LIMIT ? OFFSET ?""",
        (project, user, user, user, limit, offset),
    ).fetchall()
    return [_view(_case(conn, project, user, row[0]), user) for row in ids]


def read(conn: Connection, project: str, user: str, dispute: str) -> dict:
    return _view(_case(conn, project, user, dispute), user)


def _candidate(conn: Connection, project: str, case: Row, member: str) -> int:
    candidate = conn.execute(
        """SELECT m.user_id,coalesce(e.version,0)
           FROM project_memberships m LEFT JOIN sync_membership_epochs e ON e.membership_id=m.id
           WHERE m.project_id=? AND m.id=? AND m.state='active'
             AND m.role IN ('mentor','member','teamlead')
             AND NOT EXISTS (SELECT 1 FROM discussion_periods p
                             WHERE p.discussion_id=? AND p.member_id=m.id)""",
        (project, member, case["discussion_id"]),
    ).fetchone()
    if candidate is None or candidate[0] in (case["initiator"], case["subject"]):
        raise DomainError("reviewer_not_independent", "Выберите независимого участника.", 409)
    return candidate[1]


def act(
    conn: Connection,
    project: str,
    user: str,
    dispute: str,
    key: str,
    *,
    action: str,
    expected_version: int,
    candidate: str | None = None,
    verdict: str | None = None,
    reason: str | None = None,
    now: int,
) -> dict:
    item = _case(conn, project, user, dispute)
    current = _view(item, user)
    arguments = [action, expected_version, candidate, verdict, reason]
    digest = hashlib.sha256(encode(arguments).encode()).hexdigest()
    prior = conn.execute(
        """SELECT digest FROM discussion_dispute_requests
           WHERE dispute_id=? AND user_id=? AND request_key=?""",
        (dispute, user, key),
    ).fetchone()
    if prior:
        if prior[0] != digest:
            raise DomainError("idempotency_conflict", "Ключ связан с другим запросом.")
        return current
    if action not in current["allowed_actions"]:
        raise DomainError("moderation_action_unavailable", "Действие недоступно.", 403)
    if current["version"] != expected_version:
        raise DomainError("version_conflict", "Разбор изменился.")
    if action == "nominate":
        if candidate is None:
            raise DomainError("moderation_candidate_required", "Укажите кандидата.", 422)
        epoch = _candidate(conn, project, item, candidate)
        conn.execute(
            """INSERT INTO discussion_dispute_reviews
               (dispute_id,candidate_id,candidate_epoch,proposed_by,version)
               VALUES (?,?,?,?,1)""",
            (dispute, candidate, epoch, user),
        )
    else:
        member = item["candidate_id"]
        if _candidate(conn, project, item, member) != item["candidate_epoch"]:
            raise DomainError("version_conflict", "Полномочия кандидата изменились.")
        if action in {"approve", "accept"}:
            field = "party_approved" if action == "approve" else "candidate_accepted"
            conn.execute(
                f"UPDATE discussion_dispute_reviews SET {field}=1,version=version+1 "
                "WHERE dispute_id=?",
                (dispute,),
            )
        elif verdict in {"justified", "unjustified", "insufficient"} and reason is not None:
            conn.execute(
                """UPDATE discussion_dispute_reviews SET verdict=?,rationale=?,version=version+1
                   WHERE dispute_id=?""",
                (verdict, discussions._text(reason, 1000), dispute),
            )
            if verdict == "justified":
                discussions._advance_roster(conn, item["discussion_id"])
        else:
            raise DomainError("moderation_verdict_required", "Укажите решение и основание.", 422)
    conn.execute(
        "INSERT INTO discussion_dispute_requests VALUES (?,?,?,?)", (dispute, user, key, digest)
    )
    active = discussions._team(conn, project)
    discussions._event(
        conn,
        project,
        set(active) & {item["author_id"], item["target_id"], candidate, item["candidate_id"]},
        now,
    )
    return read(conn, project, user, dispute)
