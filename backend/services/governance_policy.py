"""Approval authority derives from project governance, independently of access roles."""

import json
from dataclasses import dataclass
from sqlite3 import Connection
from time import time

from backend.database.governance import installed
from backend.database.membership import active_role, live_project
from backend.services.errors import DomainError, not_found


@dataclass(frozen=True)
class Authority:
    owner: str
    leader: str | None
    mode: str
    version: int
    coordinator: str | None
    actions: frozenset[str]


def admission_admin(conn: Connection, project: str, actor: str, role: str) -> bool:
    """Membership administration never grants approval or moderation rights."""
    if role == "teamlead":
        return True
    state = explicit(conn, project)
    return bool(
        state
        and state[0] == actor
        and state[1] in {"collective", "delegated"}
        and role == "member"
        and not conn.execute(
            "SELECT 1 FROM project_memberships WHERE project_id=? AND role='teamlead'",
            (project,),
        ).fetchone()
    )


def require_input_admin(conn: Connection, project: str, actor: str) -> None:
    role = active_role(conn, project, actor)
    if not role:
        raise not_found("Проект")
    if not admission_admin(conn, project, actor, role):
        raise DomainError("forbidden", "Недостаточно прав для изменения исходных данных.", 403)


def can_prepare(conn: Connection, project: str, actor: str) -> bool:
    """A proposal can be drafted by the working electorate. It cannot approve itself."""
    role = active_role(conn, project, actor)
    if role == "teamlead":
        return True
    state = explicit(conn, project)
    return bool(role == "member" and state and state[1] in {"collective", "delegated"})


def require_preparation(conn: Connection, project: str, actor: str) -> None:
    if not can_prepare(conn, project, actor):
        raise DomainError("forbidden", "Подготовка предложения недоступна.", 403)


def participants(conn: Connection, project: str) -> dict[str, int]:
    return dict(
        conn.execute(
            """SELECT m.id,coalesce(e.version,0) FROM project_memberships m
               LEFT JOIN sync_membership_epochs e ON e.membership_id=m.id
               WHERE m.project_id=? AND m.state='active' AND m.role IN ('member','teamlead')
               ORDER BY m.id""",
            (project,),
        )
    )


def identity(conn: Connection, project: str, actor: str) -> tuple[str, str, int]:
    role = active_role(conn, project, actor)
    if role is None:
        raise not_found("Проект")
    member, epoch = conn.execute(
        """SELECT m.id,coalesce(e.version,0) FROM project_memberships m
           LEFT JOIN sync_membership_epochs e ON e.membership_id=m.id
           WHERE m.project_id=? AND m.user_id=?""",
        (project, actor),
    ).fetchone()
    return member, role, epoch


def explicit(conn: Connection, project: str):
    if not installed(conn):
        return None
    return conn.execute(
        "SELECT owner_id,mode,version FROM project_governance WHERE project_id=?", (project,)
    ).fetchone()


def read(conn: Connection, project: str, now: int) -> Authority:
    leader = conn.execute(
        """SELECT id,user_id FROM project_memberships
           WHERE project_id=? AND role='teamlead' AND state='active'""",
        (project,),
    ).fetchone()
    if leader is None and not live_project(conn, project):
        raise not_found("Проект")
    stored = explicit(conn, project)
    if stored is None:
        team = conn.execute(
            """SELECT 1 FROM project_memberships
               WHERE project_id=? AND role='member' AND state='active' LIMIT 1""",
            (project,),
        ).fetchone()
        return Authority(leader[1], leader[0], "teamlead" if team else "solo", 0, None, frozenset())
    leader_id = leader[0] if leader else None
    owner, mode, version = stored
    if mode == "solo" and len(participants(conn, project)) > 1:
        mode = "teamlead"
    if mode == "delegated":
        grant = conn.execute(
            """SELECT d.recipient_id,d.actions FROM governance_delegations d
               JOIN project_memberships m ON m.id=d.recipient_id
               LEFT JOIN sync_membership_epochs e ON e.membership_id=m.id
               WHERE d.project_id=? AND d.scope='coordinator' AND d.accepted_at IS NOT NULL
                 AND d.revoked_at IS NULL AND d.expires_at>? AND m.state='active'
                 AND m.role='mentor' AND d.membership_epoch=coalesce(e.version,0)
               ORDER BY d.rowid DESC LIMIT 1""",
            (project, now),
        ).fetchone()
        if grant is not None:
            return Authority(
                owner, leader_id, mode, version, grant[0], frozenset(json.loads(grant[1]))
            )
        mode = "collective"
    return Authority(owner, leader_id, mode, version, None, frozenset())


def requires_collective(authority: Authority, kind: str) -> bool:
    if authority.mode == "collective":
        return True
    if authority.mode == "delegated":
        return kind not in authority.actions
    return kind in {"ownership", "appoint_reviewer"}


def require_direct(conn: Connection, project: str, actor: str) -> None:
    """Legacy approval routes keep their old shape and use the explicit authority when present."""
    if explicit(conn, project) is None:
        return

    state = read(conn, project, int(time()))
    member, _, _ = identity(conn, project, actor)
    allowed = (state.mode == "teamlead" and member == state.leader) or (
        state.mode == "solo" and actor == state.owner
    )
    if not allowed:
        raise DomainError("governance_required", "Используйте согласование проекта.", 403)


def mentor_grant(
    conn: Connection, project: str, member: str, epoch: int, now: int, identifier: str | None = None
) -> str | None:
    if not installed(conn):
        return None
    row = conn.execute(
        """SELECT id FROM governance_delegations WHERE project_id=? AND recipient_id=?
           AND membership_epoch=? AND scope='team_mentor' AND accepted_at IS NOT NULL
           AND revoked_at IS NULL AND expires_at>? AND (? IS NULL OR id=?)
           ORDER BY accepted_at DESC,id LIMIT 1""",
        (project, member, epoch, now, identifier, identifier),
    ).fetchone()
    return row[0] if row else None


def team_mentor(conn: Connection, project: str, member: str, epoch: int, now: int) -> bool:
    return mentor_grant(conn, project, member, epoch, now) is not None


@dataclass(frozen=True)
class MentorScope:
    member: str
    team: bool
    actions: frozenset[str]


def mentor_scope(conn: Connection, project: str, actor: str | None = None) -> MentorScope | None:
    """Return membership and live team access, including on legacy request-scoped reads."""
    if actor is None:
        from backend.database.store import project_scope

        scope = project_scope.get()
        if not scope or scope[2] != "mentor":
            return None
        if scope[0] != project:
            raise not_found("Проект")
        actor = scope[1]
    member, role, epoch = identity(conn, project, actor)
    if role != "mentor":
        return None
    now = int(time())
    authority = read(conn, project, now)
    actions = authority.actions if authority.coordinator == member else frozenset()
    return MentorScope(member, team_mentor(conn, project, member, epoch, now), actions)


def require_team_view(conn: Connection, project: str, actor: str | None = None) -> None:
    scope = mentor_scope(conn, project, actor)
    if scope and not scope.team:
        raise not_found("Рабочая область")
