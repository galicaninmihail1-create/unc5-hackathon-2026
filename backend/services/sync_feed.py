"""Scope-bound resumable polling, coherent snapshots and work focus commands."""

import base64
import binascii
import hashlib
import hmac
import json
from sqlite3 import Connection
from time import time

from backend.api.work_models import BoardFilter
from backend.database.store import Repository
from backend.services import governance_policy
from backend.services.auth import unauthenticated, user_for_session
from backend.services.errors import DomainError, not_found
from backend.services.planning import _acting_member, _require_working_task
from backend.services.sync_publish import RETAINED_EVENTS, marker, personal, stamp
from backend.services.work_state import project_work_state


def authenticate(conn: Connection, actor: str, token: str | None) -> None:
    if user_for_session(conn, token).id != actor:
        raise unauthenticated()


def encode_cursor(conn: Connection, purpose: str, data: list) -> str:
    payload = json.dumps(data, separators=(",", ":"), ensure_ascii=True).encode()
    secret = conn.execute("SELECT secret FROM sync_secret WHERE id=1").fetchone()[0]
    mac = hmac.digest(secret, purpose.encode() + b":" + payload, hashlib.sha256)
    return base64.urlsafe_b64encode(mac + payload).rstrip(b"=").decode()


def decode_cursor(conn: Connection, purpose: str, value: str) -> list:
    try:
        raw = base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
        proof, payload = raw[:32], raw[32:]
        secret = conn.execute("SELECT secret FROM sync_secret WHERE id=1").fetchone()[0]
        if not hmac.compare_digest(
            proof, hmac.digest(secret, purpose.encode() + b":" + payload, hashlib.sha256)
        ):
            raise ValueError
        data = json.loads(payload)
        if not isinstance(data, list):
            raise ValueError
        return data
    except (ValueError, UnicodeError, binascii.Error) as exc:
        raise DomainError(
            "cursor_invalid", "Позиция недействительна. Загрузите новый снимок.", 409
        ) from exc


def scope_for(conn: Connection, project: str, actor: str) -> tuple[str, str, int]:
    member, role = _acting_member(conn, project, actor)
    row = conn.execute(
        "SELECT version FROM sync_membership_epochs WHERE membership_id=?", (member,)
    ).fetchone()
    return member, role, row[0] if row else 0


def _channels(member: str, role: str) -> tuple[str, str]:
    return ("mentor" if role == "mentor" else "team", personal(member))


def _positions(conn: Connection, project: str, channels: tuple[str, str]) -> list[int]:
    heads = dict(
        conn.execute(
            "SELECT channel,position FROM sync_channels WHERE project_id=? AND channel IN (?,?)",
            (project, *channels),
        )
    )
    return [heads.get(channel, 0) for channel in channels]


def _cursor_scope(conn, project, scope, now):
    member, role, epoch = scope
    # Stay on the mentor channel. A grant changes the map, never chat visibility.
    if role != "mentor":
        return scope
    grant = governance_policy.mentor_grant(conn, project, member, epoch, now)
    # Include the latest withdrawal too: a cursor preceding a temporary assignment
    # must not replay personal review events after that assignment has ended.
    last = conn.execute(
        """SELECT h.id FROM membership_events h WHERE h.project_id=?
           AND h.kind='plan_task_reviewer_changed' AND EXISTS (
             SELECT 1 FROM json_each(h.details,'$.links')
             WHERE json_extract(value,'$.id')=?)
           ORDER BY h.rowid DESC LIMIT 1""",
        (project, member),
    ).fetchone()
    state = governance_policy.read(conn, project, now)
    authority = state.version if state.coordinator == member else None
    if grant or last or authority:
        return (
            member,
            role,
            hashlib.sha256(f"{epoch}:{grant}:{last and last[0]}:{authority}".encode()).hexdigest(),
        )
    return scope


def _feed_cursor(conn, project, scope, positions):
    return encode_cursor(
        conn, "project-events", [2 if scope[1] == "mentor" else 1, project, *scope, *positions]
    )


def feed(conn: Connection, project: str, actor: str, after: str | None, limit: int) -> dict:
    scope = _cursor_scope(conn, project, scope_for(conn, project, actor), int(time()))
    channels = _channels(*scope[:2])
    if not after:
        return _resync("snapshot_required")
    try:
        version, source, member, role, epoch, first, second = decode_cursor(
            conn, "project-events", after
        )
    except (DomainError, ValueError):
        return _resync("cursor_invalid")
    if version not in {1, 2} or source != project or member != scope[0]:
        return _resync("cursor_invalid")
    if (member, role, epoch) != scope or role == "mentor" and version != 2:
        return _resync("scope_changed")
    positions = [first, second]
    heads = _positions(conn, project, channels)
    if any(n < max(0, head - RETAINED_EVENTS) for n, head in zip(positions, heads, strict=True)):
        return _resync("cursor_expired")
    if any(n > head or n < 0 for n, head in zip(positions, heads, strict=True)):
        return _resync("cursor_invalid")

    # Each branch uses its channel index. The internal order is never returned.
    sql = """SELECT ordinal,id,position,kind,object_id,version,actor_id,occurred_at,areas,channel
             FROM sync_events WHERE project_id=? AND channel=? AND position>?
             ORDER BY position LIMIT ?"""
    rows = sorted(
        [
            tuple(row)
            for channel, pos in zip(channels, positions, strict=True)
            for row in conn.execute(sql, (project, channel, pos, limit + 1))
        ],
        key=lambda row: row[0],
    )
    events = []
    for _, identifier, pos, kind, obj, object_version, author, at, areas, channel in rows[:limit]:
        positions[channels.index(channel)] = pos
        events.append(
            {
                "id": identifier,
                "project_id": project,
                "kind": kind,
                "occurred_at": at,
                "object_id": obj,
                "object_version": object_version,
                "actor_id": author,
                "source": "participant" if author else "server",
                "visibility": "personal" if channel.startswith("member:") else channel,
                "areas": json.loads(areas),
            }
        )
    return {
        "events": events,
        "cursor": _feed_cursor(conn, project, scope, positions),
        "has_more": len(rows) > limit,
        "resync_required": False,
        "reason": None,
    }


def _resync(reason: str) -> dict:
    return {
        "events": [],
        "cursor": None,
        "has_more": False,
        "resync_required": True,
        "reason": reason,
    }


def snapshot(repo: Repository, settings, project: str, actor: str) -> dict:
    from backend.services.notifications import unread_count
    from backend.services.verification import requirements_for_verification

    conn = repo.connection
    member, role, epoch = scope_for(conn, project, actor)
    now = int(time())
    work = project_work_state(repo, settings, project, actor, BoardFilter(), now)
    basis = work["basis"]

    admin = governance_policy.admission_admin(conn, project, actor, role)
    state = governance_policy.explicit(conn, project)
    pending = (
        conn.execute(
            "SELECT count(*) FROM project_memberships WHERE project_id=? AND state='pending'",
            (project,),
        ).fetchone()[0]
        if admin
        else None
    )
    req_summary = technical = None
    if work["scope"] == "team":
        revision, reqs = requirements_for_verification(conn, project)
        metric = work["progress"]["mandatory_requirements"]
        req_summary = {
            "revision_id": revision,
            "total": len(reqs),
            "mandatory": metric["denominator"],
            "confirmed_mandatory": metric["numerator"],
        }
        technical = {"approved": {}, "draft": {}}
        for kind, approval, count in conn.execute(
            """SELECT kind,state,count(*) FROM technical_revisions
               WHERE project_id=? AND state IN ('approved','draft') GROUP BY kind,state""",
            (project,),
        ):
            technical[approval][kind] = count
    return {
        "project_id": project,
        "server_time": stamp(),
        "cursor": _feed_cursor(
            conn,
            project,
            _cursor_scope(conn, project, (member, role, epoch), now),
            _positions(conn, project, _channels(member, role)),
        ),
        "access": {
            "membership_id": member,
            "role": role,
            "can_manage_project": (state[0] == actor) if state else role == "teamlead",
            "can_publish_focus": role != "mentor",
        },
        "lobby": {
            "version": basis["lobby_version"],
            "expected_participants": basis["expected_participants"],
            "active_participants": basis["active_participants"],
            "pending_participants": pending,
            "team_confirmation": basis["team_confirmation"],
        },
        "work": work,
        "requirements": req_summary,
        "technical": technical,
        "notifications_unread": unread_count(conn, actor, project),
    }


def write_focus(
    conn: Connection, project: str, actor: str, expected: int, task: str | None, key: str
) -> dict:
    member, role, epoch = scope_for(conn, project, actor)
    if role == "mentor":
        raise DomainError("forbidden", "Рабочий фокус доступен исполнителю.", 403)
    payload = json.dumps([epoch, expected, task])
    reply = conn.execute(
        "SELECT input,receipt FROM work_focus_receipts WHERE membership_id=? AND request_key=?",
        (member, key),
    ).fetchone()
    if reply:
        if reply[0] != payload:
            raise DomainError("idempotency_conflict", "Ключ связан с другой операцией.")
        return json.loads(reply[1])
    row = conn.execute(
        "SELECT task_id,version,updated_at,actor_id FROM work_focus WHERE membership_id=?",
        (member,),
    ).fetchone()
    version = row[1] if row else 0
    if version != expected:
        raise DomainError("version_conflict", "Перечитайте текущий рабочий фокус.")
    if task:
        card = _require_working_task(conn, project, task)
        if member not in [
            card["assignee_membership_id"],
            *card["additional_assignee_membership_ids"],
        ]:
            raise not_found("Назначенная рабочая задача")
        if card["status"] != "in_progress":
            raise DomainError("focus_task_not_active", "Выберите свою активную задачу.", 422)
    if row and row[0] == task:
        result = {
            "membership_id": member,
            "task_id": task,
            "version": version,
            "updated_at": row[2],
            "actor_id": row[3],
        }
    else:
        at = stamp()
        result = {
            "membership_id": member,
            "task_id": task,
            "version": version + 1,
            "updated_at": at,
            "actor_id": actor,
        }
        conn.execute(
            """INSERT INTO work_focus VALUES (?,?,?,?,?,?) ON CONFLICT(membership_id)
               DO UPDATE SET task_id=excluded.task_id,version=excluded.version,
               updated_at=excluded.updated_at,actor_id=excluded.actor_id""",
            (member, project, task, version + 1, at, actor),
        )
        marker(conn, project, "work_focus_changed", member, version + 1, actor)
    conn.execute(
        "INSERT INTO work_focus_receipts VALUES (?,?,?,?)",
        (member, key, payload, json.dumps(result)),
    )
    return result


DECISION_PATHS = {
    "team_confirmed": "/lobby",
    "membership_approved": "/members",
    "membership_left": "/members",
    "membership_removed": "/members",
    "ownership_transferred": "/members",
    "event_window_changed": "/lobby",
    "launch_roles_approved": "/working-roles",
    "launch_concepts_approved": "/concepts",
    "launch_passport_approved": "/passport",
    "plan_approved": "/plan/versions",
    "requirement_verification_recorded": "/requirements/verification",
    "milestone_confirmed": "/plan",
    "plan_task_complete": "/plan",
    "plan_task_reopen": "/plan",
    "technical_resource_changed": "/technical-workspace",
}


def decision_history(conn: Connection, project: str, actor: str, limit: int, offset: int) -> list:
    from datetime import UTC, datetime

    mentor = governance_policy.mentor_scope(conn, project, actor)
    if mentor and not mentor.team:
        raise DomainError("forbidden", "Журнал решений доступен рабочей команде.", 403)
    paths = DECISION_PATHS
    if mentor:
        paths = {
            kind: path
            for kind, path in paths.items()
            if path not in {"/members", "/technical-workspace"}
        }
        paths.update(plan_approved="/plan", requirement_verification_recorded="/requirements")
    markers = ",".join("?" for _ in paths)
    return [
        {
            "id": identifier,
            "actor_id": author,
            "kind": kind,
            "occurred_at": datetime.fromtimestamp(at, UTC),
            "object_id": obj,
            "source_path": f"/api/v1/projects/{project}{paths[kind]}",
        }
        for identifier, author, kind, at, obj in conn.execute(
            f"""SELECT id,actor_id,kind,occurred_at,coalesce(
                    json_extract(details,'$.task_id'),json_extract(details,'$.milestone_id'),
                    json_extract(details,'$.requirement_id'),json_extract(details,'$.revision_id'),
                    json_extract(details,'$.plan_id'),json_extract(details,'$.member_id'))
                FROM membership_events WHERE project_id=? AND kind IN ({markers})
                ORDER BY occurred_at DESC,rowid DESC LIMIT ? OFFSET ?""",
            (project, *paths, limit, offset),
        )
    ]
