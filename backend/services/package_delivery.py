"""Receipt metadata and private deltas over the same work-package projection."""

import json
from secrets import token_hex
from sqlite3 import Connection, Row
from time import time
from uuid import uuid4

from backend.database.store import encode
from backend.services import hako_work_package, package_handoffs, sync_feed, sync_publish
from backend.services.addressed import Addressed
from backend.services.errors import DomainError, not_found
from backend.services.work_support import digest

CORE = {
    "schema_version",
    "target",
    "purpose",
    "sources",
    "sender_id",
    "recipient_id",
    "transfer_policy",
    "instructions",
    "report_fields",
    "use",
}


def _row(conn, identifier):
    cursor = conn.cursor()
    cursor.row_factory = Row
    return cursor.execute("SELECT * FROM package_receipts WHERE id=?", (identifier,)).fetchone()


def receipt(conn, project, identifier, actor):
    member, role, epoch = sync_feed.scope_for(conn, project, actor)
    row = _row(conn, identifier)
    if not row or (row["project_id"], row["member_id"], row["role"], row["epoch"]) != (
        project,
        member,
        role,
        epoch,
    ):
        raise not_found("Рабочий пакет")
    return row


def _check(row, now):
    if row["revoked_at"] is not None:
        raise not_found("Рабочий пакет")
    if row["expires_at"] <= now:
        raise DomainError("package_expired", "Срок ссылки истёк.")


def _lineage(conn, row, now):
    previous = None
    seen = {row["id"]}
    current = row
    while current["previous_id"]:
        parent = _row(conn, current["previous_id"])
        if (
            not parent
            or parent["id"] in seen
            or any(
                row[k] != parent[k] for k in ("project_id", "task_id", "member_id", "role", "epoch")
            )
        ):
            raise not_found("Рабочий пакет")
        _check(parent, now)
        seen.add(parent["id"])
        if previous is None:
            previous = parent
        current = parent
    return previous


def _manifest(conn, row, actor, now):
    _check(row, now)
    previous = _lineage(conn, row, now)
    if row["stale_at"] is not None:
        raise DomainError("package_context_changed", "Источники изменились. Запросите новый пакет.")
    manifest = hako_work_package.reopen(
        conn,
        row["project_id"],
        actor,
        row["task_id"],
        row["basis"],
        tool=row["tool"],
        kind=row["kind"],
        handoff=json.loads(row["handoff"]) if row["handoff"] else None,
    )
    if previous is None:
        return manifest | {"context_mode": "full"}
    # A previous document may be superseded. Only compare per-section fingerprints,
    # never read, copy or re-authorize its former material.
    hashes = json.loads(previous["section_hashes"])
    keep = {
        key: value
        for key, value in manifest.items()
        if key in CORE or digest(value) != hashes.get(key)
    }
    return keep | {
        "context_mode": "delta",
        "removed_sections": sorted(hashes.keys() - manifest.keys()),
        "unchanged_sections": sorted(manifest.keys() - keep.keys()),
        "continuity": "Замените изменённые разделы. Удалите перечисленные устаревшие разделы.",
    }


def read(conn, row, actor, now):
    return {
        "package_id": row["id"],
        "task_id": row["task_id"],
        "expires_at": row["expires_at"],
        "manifest": _manifest(conn, row, actor, now),
    }


def issue(conn, project, actor, body, key, now):
    member, role, epoch = sync_feed.scope_for(conn, project, actor)
    task = str(body.task_id)
    request_hash = digest(body.model_dump(mode="json"))
    signer = [project, member, role, epoch]

    def identify(parts):
        return "p2." + digest(sync_feed.encode_cursor(conn, "package-receipt", signer + parts))

    def prior(lookup):
        # Pre-existing receipts used the keyed lookup itself as their public ID.
        # New receipts keep it only inside the expiring idempotency record.
        match = conn.execute(
            """SELECT id FROM package_receipts
               WHERE project_id=? AND (id=? OR request_digest GLOB ?)""",
            (project, lookup, lookup + ":*"),
        ).fetchone()
        if match:
            old = receipt(conn, project, match[0], actor)
            if key and old["request_digest"].rsplit(":", 1)[-1] != request_hash:
                raise DomainError("idempotency_conflict", "Ключ связан с другим запросом.")
            return read(conn, old, actor, now)

    if key:
        lookup = identify(["key", key])
        if saved := prior(lookup):
            return saved
    handoff = body.handoff.model_dump(mode="json") if body.handoff else None
    package = hako_work_package.issue(
        conn, project, actor, task, kind=body.kind, tool=body.tool, handoff=handoff
    )
    manifest = package["manifest"]
    expires = (now // 3600 + 24) * 3600
    previous_id = None
    if body.previous_context_confirmed:
        if not body.previous_package_id:
            raise DomainError("package_reference_required", "Укажите предыдущий пакет.", 422)
        parent = receipt(conn, project, body.previous_package_id, actor)
        _check(parent, now)
        _lineage(conn, parent, now)
        previous_handoff = json.loads(parent["handoff"]) if parent["handoff"] else {}
        if parent["task_id"] != task or any(
            previous_handoff.get(k) != (handoff or {}).get(k)
            for k in ("from_member_id", "from_task_id", "transition")
        ):
            raise DomainError("package_context_changed", "Уточните контекст предыдущей работы.")
        previous_id = parent["id"]
        expires = min(expires, parent["expires_at"])
    if not key:
        lookup = identify(["content", task, package["basis_token"], expires, previous_id])
        if saved := prior(lookup):
            return saved
    # Reissuing after cleanup must never reactivate a previously revoked link.
    identifier = "p2." + token_hex(32)
    hashes = {k: digest(v) for k, v in manifest.items()}
    conn.execute(
        """INSERT INTO package_receipts
           (id,project_id,member_id,role,epoch,task_id,kind,tool,handoff,request_digest,
            expires_at,basis,section_hashes,previous_id)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            identifier,
            *signer,
            task,
            body.kind,
            None if manifest["target"] == "manual" else manifest["target"],
            encode(handoff) if handoff else None,
            lookup + ":" + request_hash,
            expires,
            package["basis_token"],
            encode(hashes),
            previous_id,
        ),
    )
    result = read(conn, receipt(conn, project, identifier, actor), actor, now)
    _changed(conn, project, member)
    return result


def _changed(conn: Connection, project: str, member: str) -> None:
    sync_publish.publish(
        conn,
        project,
        sync_publish.personal(member),
        "work_packages_changed",
        None,
        None,
        None,
        str(uuid4()),
        sync_publish.stamp(),
    )


def _recipient(
    offers: package_handoffs.Offers, member: str, task: str, transition: str | None
) -> bool:
    work = offers.work
    if not work.authority or task not in work.tasks or member not in offers.members:
        return False
    if transition == "team_presentation":
        return offers.presentation_recipient(member)
    return member in package_handoffs.assigned(work.tasks[task]) or (
        work.authority.mode in {"solo", "teamlead"} and member == work.authority.leader
    )


def listing(
    conn: Connection, project: str, actor: str, now: int, limit: int, offset: int
) -> list[dict]:
    """Recover only this admission's issued receipts. Never return stale source data."""
    member, role, epoch = sync_feed.scope_for(conn, project, actor)
    if role not in {"member", "teamlead"}:
        return []
    cursor = conn.cursor()
    cursor.row_factory = Row
    cursor.execute(
        """SELECT *,json_extract(handoff,'$.transition') AS transition
           FROM package_receipts WHERE project_id=? AND member_id=? AND role=? AND epoch=?
             AND revoked_at IS NULL AND expires_at>? ORDER BY rowid DESC""",
        (project, member, role, epoch, now),
    )
    offers = None
    result = []
    for row in cursor:
        if offers is None:
            offers = package_handoffs.Offers(conn, project, now)
        if not _recipient(offers, member, row["task_id"], row["transition"]):
            continue
        try:
            fresh = _manifest(conn, row, actor, now)
        except DomainError as exc:
            if exc.code not in {
                "package_context_changed",
                "package_tool_unavailable",
                "package_source_missing",
            }:
                continue
            fresh = None
        if offset:
            offset -= 1
            continue
        result.append(
            {
                "package_id": row["id"],
                "task_id": row["task_id"],
                "kind": row["kind"],
                "status": "ready" if fresh else "stale",
                "version": fresh["sources"]["task_version"] if fresh else None,
                "expires_at": row["expires_at"],
                "allowed_actions": ["download", "revoke"] if fresh else ["revoke"],
            }
        )
        if len(result) == limit:
            break
    return result


def revoke(conn, project, identifier, actor, now):
    row = receipt(conn, project, identifier, actor)
    if row["revoked_at"] is not None:
        return
    conn.execute(
        """WITH RECURSIVE tree(id) AS (
            SELECT id FROM package_receipts WHERE id=? AND project_id=?
            UNION SELECT r.id FROM package_receipts r JOIN tree t ON t.id=r.previous_id
        ) UPDATE package_receipts SET revoked_at=coalesce(revoked_at,?)
          WHERE id IN (SELECT id FROM tree)""",
        (identifier, project, now),
    )
    _changed(conn, project, row["member_id"])
    refresh(conn, project, now)


def refresh(conn, project, now=None):
    if conn.execute("PRAGMA user_version").fetchone()[0] < 39:
        return
    now = int(time()) if now is None else now
    offers = package_handoffs.Offers(conn, project, now)
    work = offers.work
    notices = Addressed(conn, project, "packages", now, work.people)
    if work.authority:
        for member in sorted(offers.members):
            choices = offers.for_member(member)
            starters = [item["task_id"] for item in choices if item["kind"] == "starter"]
            if starters:
                notices.send(member, "starter_offer", "info", [work.plan["id"], member])
            for item in choices:
                if item["kind"] == "integration":
                    notices.send(
                        member,
                        "handoff_offer",
                        "info",
                        item["handoff"]["basis"],
                        task=item["task_id"],
                    )
    rows = conn.execute(
        """SELECT id,member_id,role,epoch,task_id,expires_at,stale_at,
                  json_extract(handoff,'$.transition') FROM package_receipts
           WHERE project_id=? AND expires_at>? AND revoked_at IS NULL""",
        (project, now),
    ).fetchall()
    changed = set()
    for identifier, member, role, epoch, task, expires, stale, transition in rows:
        person = work.people.get(member)
        if not work.authority or not person or person[1:3] != (role, epoch):
            conn.execute("UPDATE package_receipts SET revoked_at=? WHERE id=?", (now, identifier))
            continue
        if not stale:
            try:
                _manifest(conn, _row(conn, identifier), person[0], now)
                continue
            except DomainError:
                conn.execute("UPDATE package_receipts SET stale_at=? WHERE id=?", (now, identifier))
                changed.add(member)
        if _recipient(offers, member, task, transition):
            notices.send(
                member, "package_outdated", "warning", identifier, task=task, until=expires
            )
    for member in sorted(changed):
        _changed(conn, project, member)
    notices.finish()
