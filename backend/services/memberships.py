"""Transactional team management and invitation redemption."""

import secrets
from hashlib import sha256
from sqlite3 import Connection, Cursor, Row
from time import time
from uuid import uuid4

from backend.database.defense import project_archived
from backend.database.guests import is_guest
from backend.database.hako import stale_jobs
from backend.database.lobby import bump_lobby
from backend.database.membership import active_role, live_project_sql, record_event
from backend.database.store import Database, Repository
from backend.services import governance_policy
from backend.services.assignments import end_assignments
from backend.services.auth import TOKEN_FORMAT, forbidden, unauthenticated, user_for_session
from backend.services.errors import DomainError, not_found

INVITATION_FIELDS = (
    "id, project_id, author_id, role, created_at, expires_at, revoked_at, max_uses, uses"
)
MEMBERS = """SELECT m.id, m.project_id, m.user_id, u.display_name, m.role, m.state
             FROM project_memberships m JOIN users u ON u.id = m.user_id"""


def _digest(token: str) -> str:
    return sha256(token.encode()).hexdigest()


def _role(conn: Connection, project: str, actor: str, *, lead: bool = False) -> str:
    role = active_role(conn, project, actor)
    if role is None:
        raise not_found("Проект")
    if lead and role != "teamlead":
        raise forbidden()
    return role


def _require_administrator(conn: Connection, project: str, actor: str) -> None:
    if not governance_policy.admission_admin(conn, project, actor, _role(conn, project, actor)):
        raise forbidden()


def _inviting_grant(conn: Connection, project: str, actor: str) -> str | None:
    now = int(time())
    authority = governance_policy.read(conn, project, now)
    if "invite_mentor" not in authority.actions:
        return None
    grant = conn.execute(
        """SELECT d.id FROM governance_delegations d JOIN project_memberships m
           ON m.id=d.recipient_id AND m.project_id=d.project_id
           LEFT JOIN sync_membership_epochs e ON e.membership_id=m.id
           WHERE d.project_id=? AND m.user_id=? AND m.id=? AND d.scope='coordinator'
             AND d.accepted_at IS NOT NULL AND d.revoked_at IS NULL AND d.expires_at>?
             AND d.membership_epoch=coalesce(e.version,0) ORDER BY d.rowid DESC LIMIT 1""",
        (project, actor, authority.coordinator, now),
    ).fetchone()
    return grant[0] if grant else None


def _invitation_current(conn: Connection, project: str, invitation: str) -> bool:
    row = conn.execute(
        """SELECT actor_id,json_extract(details,'$.inviting_grant') FROM membership_events
           WHERE project_id=? AND kind='invitation_created'
             AND json_extract(details,'$.invitation_id')=?""",
        (project, invitation),
    ).fetchone()
    return bool(row and (row[1] is None or row[1] == _inviting_grant(conn, project, row[0])))


def _member(conn: Connection, project: str, member_id: str) -> dict:
    row = conn.execute(MEMBERS + " WHERE m.project_id = ? AND m.id = ?", (project, member_id))
    return _required(row, "Участник")


def _required(cursor: Cursor, resource: str) -> dict:
    row = cursor.fetchone()
    if row is None:
        raise not_found(resource)
    return dict(row)


class MembershipService:
    def __init__(self, database: Database) -> None:
        self.database = database

    @staticmethod
    def _connection(repo: Repository) -> Connection:
        conn = repo.connection
        conn.row_factory = Row
        return conn

    def create_invite(
        self, project: str, actor: str, role: str, expires_in: int, max_uses: int
    ) -> dict:
        with self.database.transaction(write=True) as repo:
            conn = self._connection(repo)
            now = int(time())
            _, actor_role, _ = governance_policy.identity(conn, project, actor)
            delegation = {}
            if role == "mentor":
                if actor_role == "teamlead":
                    governance_policy.require_direct(conn, project, actor)
                elif grant := _inviting_grant(conn, project, actor):
                    delegation["inviting_grant"] = grant
                else:
                    raise forbidden()
            elif not governance_policy.admission_admin(conn, project, actor, actor_role):
                raise forbidden()
            invite, token = str(uuid4()), secrets.token_urlsafe(32)
            conn.execute(
                """INSERT INTO invitations
                   (id, project_id, author_id, role, token_hash, created_at, expires_at, max_uses)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (invite, project, actor, role, _digest(token), now, now + expires_in, max_uses),
            )
            record_event(
                conn,
                project,
                actor,
                "invitation_created",
                invitation_id=invite,
                role=role,
                **delegation,
            )
            row = conn.execute(
                f"SELECT {INVITATION_FIELDS} FROM invitations WHERE id = ?", (invite,)
            )
            return _required(row, "Приглашение") | {"token": token}

    def list_invites(self, project: str, actor: str) -> list[dict]:
        with self.database.transaction() as repo:
            conn = self._connection(repo)
            _require_administrator(conn, project, actor)
            return [
                dict(row)
                for row in conn.execute(
                    f"""SELECT {INVITATION_FIELDS} FROM invitations
                        WHERE project_id = ? ORDER BY created_at DESC, id""",
                    (project,),
                )
            ]

    def revoke(self, project: str, actor: str, invite: str) -> None:
        with self.database.transaction(write=True) as repo:
            conn = self._connection(repo)
            _require_administrator(conn, project, actor)
            row = _required(
                conn.execute(
                    "SELECT revoked_at FROM invitations WHERE id = ? AND project_id = ?",
                    (invite, project),
                ),
                "Приглашение",
            )
            if row["revoked_at"] is None:
                conn.execute(
                    "UPDATE invitations SET revoked_at = ? WHERE id = ?", (int(time()), invite)
                )
                record_event(conn, project, actor, "invitation_revoked", invitation_id=invite)

    def accept(self, actor: str, invitation: str, session: str | None) -> dict:
        with self.database.transaction(write=True) as repo:
            conn = self._connection(repo)
            if user_for_session(conn, session).id != actor:
                raise unauthenticated()
            return redeem_invitation(conn, actor, invitation)

    def list_members(self, project: str, actor: str) -> list[dict]:
        with self.database.transaction() as repo:
            conn = self._connection(repo)
            role = _role(conn, project, actor)
            admin = governance_policy.admission_admin(conn, project, actor, role)
            scope = (
                governance_policy.mentor_scope(conn, project, actor) if role == "mentor" else None
            )
            if (
                scope
                and not scope.team
                and not scope.actions.intersection({"responsibility", "roles", "replan", "plan"})
            ):
                return [_member(conn, project, scope.member)]
            return [
                dict(row)
                for row in conn.execute(
                    MEMBERS
                    + """ WHERE m.project_id = ? AND (m.state = 'active' OR ?)
                                  ORDER BY u.display_name, m.id""",
                    (project, admin),
                )
            ]

    def approve(self, project: str, actor: str, member_id: str) -> dict:
        with self.database.transaction(write=True) as repo:
            conn = self._connection(repo)
            _require_administrator(conn, project, actor)
            member = _member(conn, project, member_id)
            if member["state"] == "active":
                return member
            if member["state"] != "pending":
                raise DomainError("membership_not_pending", "Нет заявки на вступление.")
            if member["role"] == "mentor":
                source = conn.execute(
                    """SELECT json_extract(details,'$.invitation_id') FROM membership_events
                       WHERE project_id=? AND kind='membership_requested'
                       AND json_extract(details,'$.member_id')=? ORDER BY rowid DESC LIMIT 1""",
                    (project, member_id),
                ).fetchone()
                if not source or not _invitation_current(conn, project, source[0]):
                    raise DomainError(
                        "invitation_unavailable", "Полномочие приглашения недоступно."
                    )
            if (
                member["role"] == "member"
                and len(governance_policy.participants(conn, project)) >= 50
            ):
                raise DomainError("team_capacity", "В разработке уже участвуют 50 человек.")
            conn.execute(
                "UPDATE project_memberships SET state = 'active' WHERE id = ?", (member_id,)
            )
            bump_lobby(conn, project)
            record_event(conn, project, actor, "membership_approved", member_id=member_id)
            return member | {"state": "active"}

    def end(self, project: str, actor: str, member_id: str | None = None) -> None:
        with self.database.transaction(write=True) as repo:
            conn = self._connection(repo)
            if member_id is None:
                member = _required(
                    conn.execute(
                        MEMBERS + " WHERE m.project_id = ? AND m.user_id = ?", (project, actor)
                    ),
                    "Участник",
                )
                state, kind = "left", "membership_left"
            else:
                _role(conn, project, actor, lead=True)
                governance_policy.require_direct(conn, project, actor)
                member = _member(conn, project, member_id)
                state, kind = "removed", "membership_removed"
            authority = governance_policy.explicit(conn, project)
            if member["role"] == "teamlead":
                if (
                    member_id is not None
                    or not authority
                    or authority[0] == actor
                    or authority[1] not in {"collective", "delegated"}
                ):
                    raise DomainError("teamlead_required", "Сначала передайте полномочия тимлида.")
                # The team already confirmed a different mode and a separate owner.
                conn.execute(
                    "UPDATE project_memberships SET role='member' WHERE id=?", (member["id"],)
                )
                if active_role(conn, project, authority[0]) is None:
                    raise DomainError("owner_required", "Нужен действующий владелец проекта.")
                stale_jobs(conn, project, time())
            elif authority and authority[0] == member["user_id"]:
                raise DomainError("owner_required", "Сначала передайте проект другому владельцу.")
            end_member(
                repo, project, actor, member["id"], member["state"], state, kind, int(time())
            )

    def transfer(self, project: str, actor: str, member_id: str) -> dict:
        with self.database.transaction(write=True) as repo:
            conn = self._connection(repo)
            _role(conn, project, actor, lead=True)
            if governance_policy.explicit(conn, project) is not None:
                raise DomainError("governance_required", "Используйте согласование проекта.", 403)
            source_id = conn.execute(
                "SELECT id FROM project_memberships WHERE project_id=? AND user_id=?",
                (project, actor),
            ).fetchone()[0]
            return change_lead(conn, project, actor, source_id, member_id, legacy=True)


def redeem_invitation(conn: Connection, actor: str, token: str) -> dict:
    invalid = DomainError("invitation_unavailable", "Приглашение недоступно.", 404)
    if not TOKEN_FORMAT.fullmatch(token):
        raise invalid
    conn.row_factory = Row
    invite = conn.execute(
        f"""SELECT i.id, i.project_id, i.role, i.uses, i.max_uses FROM invitations i
           WHERE i.token_hash = ? AND i.revoked_at IS NULL AND i.expires_at > ?
           AND {live_project_sql(conn, "i.project_id")}""",
        (_digest(token), int(time())),
    ).fetchone()
    if invite is None or (invite["role"] == "mentor" and is_guest(conn, actor)):
        raise invalid
    project = invite["project_id"]
    if project_archived(conn, project):
        raise invalid
    if invite["role"] == "mentor" and not _invitation_current(conn, project, invite["id"]):
        raise invalid
    existing = conn.execute(
        MEMBERS + " WHERE m.project_id = ? AND m.user_id = ?", (project, actor)
    ).fetchone()
    redeemed = conn.execute(
        "SELECT 1 FROM invitation_redemptions WHERE invitation_id = ? AND user_id = ?",
        (invite["id"], actor),
    ).fetchone()
    if existing and existing["state"] in {"active", "pending"}:
        if redeemed or invite["uses"] < invite["max_uses"]:
            return dict(existing)
        raise invalid
    if redeemed or invite["uses"] >= invite["max_uses"]:
        raise invalid
    member_id = existing["id"] if existing else str(uuid4())
    conn.execute(
        """INSERT INTO project_memberships (id, project_id, user_id, role, state)
           VALUES (?, ?, ?, ?, 'pending') ON CONFLICT(project_id, user_id)
           DO UPDATE SET role = excluded.role, state = 'pending'""",
        (member_id, project, actor, invite["role"]),
    )
    conn.execute("INSERT INTO invitation_redemptions VALUES (?, ?)", (invite["id"], actor))
    conn.execute("UPDATE invitations SET uses = uses + 1 WHERE id = ?", (invite["id"],))
    record_event(
        conn,
        project,
        actor,
        "membership_requested",
        member_id=member_id,
        invitation_id=invite["id"],
        role=invite["role"],
    )
    return _member(conn, project, member_id)


def end_member(
    repo: Repository,
    project: str,
    actor: str,
    member_id: str,
    previous: str,
    state: str,
    kind: str,
    at: int,
) -> None:
    if previous not in {"active", "pending"}:
        return
    conn = repo.connection
    conn.execute("UPDATE project_memberships SET state=? WHERE id=?", (state, member_id))
    if previous == "active":
        bump_lobby(conn, project)
        end_assignments(repo, project, actor, member_id)
    if conn.execute("PRAGMA user_version").fetchone()[0] >= 19:
        from backend.services import discussions

        forced = state == "removed"
        author = (
            conn.execute(
                "SELECT id FROM project_memberships WHERE project_id=? AND user_id=?",
                (project, actor),
            ).fetchone()[0]
            if forced
            else member_id
        )
        discussions.end_project_membership(conn, project, member_id, author, forced=forced, now=at)
    record_event(conn, project, actor, kind, member_id=member_id)


def change_lead(conn, project, actor, source_id, member_id, *, legacy=False):
    """Update the working role without changing explicit administrative ownership."""
    previous = conn.row_factory
    conn.row_factory = Row
    try:
        target = _member(conn, project, member_id)
    finally:
        conn.row_factory = previous
    if (
        target["role"] != "member"
        or target["state"] != "active"
        or is_guest(conn, target["user_id"])
    ):
        raise DomainError("invalid_successor", "Выберите активного участника команды.")
    conn.execute(
        "UPDATE project_memberships SET role='member' WHERE project_id=? AND id=?",
        (project, source_id),
    )
    conn.execute("UPDATE project_memberships SET role='teamlead' WHERE id=?", (member_id,))
    if conn.execute("PRAGMA user_version").fetchone()[0] >= 19:
        from backend.services import discussions

        discussions.refresh_project_roles(
            conn, project, (source_id, member_id) if source_id else (member_id,)
        )
    bump_lobby(conn, project)
    record_event(
        conn,
        project,
        actor,
        "ownership_transferred" if legacy else "teamlead_changed",
        source_id=source_id,
        target_id=member_id,
    )
    stale_jobs(conn, project, time())
    return target | {"role": "teamlead"}
