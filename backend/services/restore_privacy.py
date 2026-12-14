"""Reconcile a closed SQLite copy with the protected, current DR-018 registry.

The registry can withdraw privileges, never grant new ones. It does not carry
content, credentials or encryption keys. Its freshness still requires trusted
storage outside the backup being restored.
"""

import hashlib
import hmac
import json
from datetime import UTC, datetime
from sqlite3 import Connection, Row
from time import time_ns

from backend.database.store import Repository
from backend.services import (
    account_lifecycle,
    discussion_excerpts,
    external_processing,
    hako_memory,
    package_delivery,
    practice,
    work_support,
)
from backend.services.memberships import end_member

# Compare opaque fingerprints of grants using their real identity, recipient and
# revision. Only a grant already present on both sides can survive a restore.
_GRANTS = {
    "external": """SELECT project_id,scope,subject_id,actor_id,membership_id,epoch,
                    policy_version,version,evidence FROM external_processing_consents
                    WHERE allowed=1""",
    "receipt": """SELECT job_id,evidence_hash FROM external_processing_receipts
                   WHERE invalidated_at IS NULL""",
    "support": """SELECT id,project_id,version,contact,contact_state,escalation,audience
                   FROM work_support WHERE closed_at IS NULL AND (contact_state IN
                   ('requested','accepted','deferred','answered','declined')
                   OR escalation='consented')""",
    "practice": """SELECT id,project_id,version,member_id,epoch,state,specialist,authority
                    FROM practice_sessions WHERE closed_at IS NULL""",
    "memory": """SELECT id,version,state_version,state,thread_id,member_id,source_id,content_key
                  FROM hako_memory_revisions WHERE state IN ('consented','pending','deferred')""",
    "excerpt": """SELECT id,project_id,discussion_id,version,author_period_id,source_digest,
                  purpose,start_offset,end_offset FROM discussion_excerpt_grants
                  WHERE revoked_at IS NULL""",
    "delegation": """SELECT id,recipient_id,membership_epoch,scope,actions,version,
                      accepted_at,expires_at FROM governance_delegations
                      WHERE revoked_at IS NULL""",
    "invitation": """SELECT id,project_id,author_id,role,uses,max_uses,expires_at
                      FROM invitations WHERE revoked_at IS NULL""",
    "guest": "SELECT user_id,recovery_hash FROM guest_identities",
    "speaker": """SELECT member_id,epoch,version FROM presentation_choice WHERE willing=1""",
    "export": """SELECT id,member_id,epoch,data_digest,expires_at FROM personal_data_exports
                 WHERE revoked_at IS NULL""",
    "package": """SELECT id,project_id,member_id,epoch,basis,expires_at,stale_at
                  FROM package_receipts WHERE revoked_at IS NULL""",
    "governance": """SELECT id,version,basis FROM governance_proposals WHERE status='pending'""",
    "discussion": """SELECT id,version,roster_version FROM discussion_proposals
                     WHERE state='pending'""",
}

# A decision changing the owner, assignment, role, period or a moderation hold
# cannot be reconstructed from fingerprints or invented by a restore operator.
# Refuse to open the old copy when these protections cannot be reconciled.
_AUTHORITY = {
    "membership": """SELECT m.project_id,m.id,m.user_id,m.state,m.role,coalesce(e.version,0)
             FROM project_memberships m LEFT JOIN sync_membership_epochs e ON e.membership_id=m.id
             WHERE m.state IN ('active','pending')""",
    "ownership": """SELECT p.id,g.owner_id,g.mode,o.id,o.archive_version,o.archived_at,
                      s.project_id FROM projects p
                      LEFT JOIN project_governance g ON g.project_id=p.id
                      LEFT JOIN project_outcomes o ON o.project_id=p.id
                      LEFT JOIN project_sealed_archives s ON s.project_id=p.id""",
    "responsibility": """SELECT task_id,membership_id,version FROM task_assignments
                         WHERE membership_id IS NOT NULL AND ended=0""",
    "review": """SELECT id,json_extract(data,'$.reviewer_membership_id') FROM tasks
               WHERE json_extract(data,'$.reviewer_membership_id') IS NOT NULL""",
    "period": """SELECT id,discussion_id,member_id,membership_epoch,floor,ceiling
                 FROM discussion_periods WHERE ended_reason IS NULL""",
    "discussion_status": "SELECT id,issue_id,state,roster_version FROM discussions",
    "moderation": """SELECT m.id,m.discussion_id,r.version,r.candidate_id,r.candidate_epoch,
                     r.verdict,s.settled_at FROM discussion_moderation m
                     LEFT JOIN discussion_dispute_reviews r ON r.dispute_id=m.id
                     LEFT JOIN discussion_dispute_settlements s ON s.dispute_id=m.id""",
    "dissent": """SELECT proposal_id,member_id FROM discussion_ballots
                  WHERE expressed_dissent=1""",
    "canonical": "SELECT project_id,absorbed_id,canonical_id,decision_id FROM problem_merges",
}


def _stamp(secret: bytes, kind: str, data: object) -> str:
    raw = json.dumps([kind, data], sort_keys=True, allow_nan=False, separators=(",", ":")).encode()
    return hmac.new(secret, b"hakai:private-restore:2:" + raw, hashlib.sha256).hexdigest()


def _key(conn: Connection) -> bytes:
    return conn.execute("SELECT secret FROM sync_secret WHERE id=1").fetchone()[0]


def _fingerprint(conn, secret, name, row):
    basis = list(row)
    if name == "review" and conn.execute("PRAGMA user_version").fetchone()[0] >= 45:
        active = conn.execute(
            "SELECT revision FROM current_task_reviewers WHERE task_id=?", (row[0],)
        ).fetchone()
        if not active or active[0]:
            basis.append(active[0] if active else None)
    if name == "external":
        project, scope = row[:2]
        if scope == "case_source":
            basis.append(external_processing.audience_revision(conn, project, {}))
        elif scope == "message_source" and "ordinary_project" in json.loads(row[-1]):
            basis.append(external_processing.audience_revision(conn, project, {"team_basis": True}))
        elif scope in ("project", "dialogue_project", "operation_project"):
            governance = conn.execute(
                "SELECT version FROM project_governance WHERE project_id=?", (project,)
            ).fetchone()
            basis.append(governance[0] if governance else None)
    return _stamp(secret, name, basis)


def _snapshot(conn, secret, queries):
    return {
        name: sorted(
            _fingerprint(conn, secret, name, row)
            for row in conn.execute(sql)
            if name != "receipt" or external_processing.current_receipt(conn, row[0])
        )
        for name, sql in queries.items()
    }


def _daily_usage(conn: Connection, key: bytes, issued: int) -> list:
    # Same UTC boundary as daily_reserved_calls. Preserve charge identities, never
    # a job, lease token, original payload or a deleted account's identifier.
    day = (issued // 1_000_000_000) // 86400 * 86400
    return [
        [
            call,
            purpose,
            at,
            dialogue,
            project,
            _stamp(key, "actor", actor) if actor else None,
            defense,
            outcome if outcome in {"received", "not_sent"} else "unknown",
        ]
        for call, purpose, at, dialogue, project, actor, defense, outcome in conn.execute(
            """SELECT id,purpose,reserved_at,conversation,charged_project_id,charged_actor_id,
                      charged_defense,outcome FROM ai_usage WHERE reserved_at>=? ORDER BY id""",
            (day,),
        )
    ]


def _restore_usage(conn: Connection, key: bytes, ledger: list, now: int) -> None:
    actors = {
        _stamp(key, "actor", actor): actor
        for (actor,) in conn.execute(
            """SELECT id FROM users WHERE NOT EXISTS (
               SELECT 1 FROM account_tombstones WHERE user_id=users.id)"""
        )
    }
    for call, purpose, at, dialogue, project, actor, defense, outcome in ledger:
        if outcome == "not_sent":
            # A reservation pending at backup time can have been released before dispatch.
            conn.execute(
                """UPDATE ai_usage SET completed_at=?,outcome='not_sent'
                   WHERE id=? AND completed_at IS NULL""",
                (now, call),
            )
            continue
        conn.execute(
            """INSERT INTO ai_usage(id,job_id,attempt_token,purpose,reserved_at,completed_at,
                       outcome,conversation,charged_project_id,charged_actor_id,charged_defense)
               VALUES (?,NULL,'restored',?,?,?,?,?,?,?,?)
               ON CONFLICT(id) DO NOTHING""",
            (call, purpose, at, now, outcome, dialogue, project, actors.get(actor), defense),
        )


def complete_registry(conn: Connection, accounts: dict) -> dict:
    key = _key(conn)
    issued = time_ns()
    markers = conn.execute(
        """SELECT kind,target,version,withdrawn_at,request_digest FROM privacy_revocations
           WHERE kind IN ('project','history','message') ORDER BY kind,target,version"""
    )
    removals = conn.execute(
        """SELECT m.id,e.actor_id,e.kind,e.occurred_at FROM project_memberships m
           JOIN membership_events e ON e.rowid=(
             SELECT max(rowid) FROM membership_events WHERE project_id=m.project_id
               AND kind IN ('membership_removed','membership_left')
               AND json_extract(details,'$.member_id')=m.id)
            WHERE m.state IN ('left','removed') ORDER BY m.id"""
    )
    record = accounts | {
        "revision": 2,
        "issued_at_ns": issued,
        "daily_usage": _daily_usage(conn, key, issued),
        "withdrawals": [list(row) for row in markers],
        "departures": [list(row) for row in removals],
        "permissions": _snapshot(conn, key, _GRANTS),
        "authority": _snapshot(conn, key, _AUTHORITY),
    }
    return record | {"proof": _stamp(key, "registry", record)}


def verify(conn: Connection, registry: dict) -> None:
    data = dict(registry)
    proof = data.pop("proof", None)
    issued = data.get("issued_at_ns")
    if (
        set(data)
        != {
            "format",
            "accounts",
            "revision",
            "issued_at_ns",
            "daily_usage",
            "withdrawals",
            "departures",
            "permissions",
            "authority",
        }
        or data["revision"] != 2
        or type(issued) is not int
        or not 0 < issued < 2**63
        or not isinstance(proof, str)
        or not proof.isascii()
        or not hmac.compare_digest(proof, _stamp(_key(conn), "registry", data))
    ):
        raise ValueError("Missing or invalid restore registry for this database")
    watermark = conn.execute(
        "SELECT max(version) FROM privacy_revocations WHERE kind='registry'"
    ).fetchone()[0]
    if watermark and issued < watermark:
        raise ValueError("Outdated restore registry")


def _tombstones(repo, registry):
    conn = repo.connection
    for kind, target, version, at, digest in registry["withdrawals"]:
        if kind == "project":
            repo.delete("projects", target)
        elif kind == "history":
            # A backup made after this exact deletion may already have a new
            # history and independent export grants. Only retire its old prefix.
            if conn.execute(
                "SELECT 1 FROM chat_messages WHERE thread_id=? AND sequence<=? LIMIT 1",
                (target, version),
            ).fetchone():
                account_lifecycle.clear_history(conn, target, version, at)
        elif kind != "message":
            raise ValueError("Unknown withdrawal")
        conn.execute(
            """INSERT INTO privacy_revocations(kind,target,version,withdrawn_at,request_digest)
               VALUES (?,?,?,?,?) ON CONFLICT(kind,target,version) DO NOTHING""",
            (kind, target, version, at, digest),
        )
    for member, actor, kind, at in registry["departures"]:
        item = conn.execute(
            """SELECT project_id,state,role FROM project_memberships
               WHERE id=? AND state IN ('active','pending')""",
            (member,),
        ).fetchone()
        if item is None:
            continue
        if (
            item[2] == "teamlead"
            or not conn.execute(
                "SELECT 1 FROM project_memberships WHERE project_id=? AND user_id=?",
                (item[0], actor),
            ).fetchone()
        ):
            raise ValueError("Restore requires current ownership and membership decisions")
        state = "removed" if kind == "membership_removed" else "left"
        end_member(repo, item[0], actor, member, item[1], state, kind, at)


def _withdraw(conn, kind, row, now):
    if kind == "external":
        project, scope, subject = row[:3]
        external_processing.invalidate(conn, project, scope, subject, now)
        conn.execute(
            """UPDATE external_processing_consents SET allowed=0,version=version+1,
               evidence='[]',recorded_at=? WHERE project_id=? AND scope=? AND subject_id=?""",
            (now, project, scope, subject),
        )
    elif kind == "receipt":
        conn.execute(
            "UPDATE external_processing_receipts SET invalidated_at=? WHERE job_id=?", (now, row[0])
        )
        conn.execute(
            """UPDATE ai_jobs SET state='stale',error_code='context_changed'
                        WHERE id=? AND state='succeeded'""",
            (row[0],),
        )
    elif kind == "support":
        conn.execute(
            """UPDATE work_support SET contact=NULL,contact_state='withdrawn',advice=NULL,
               audience=NULL,escalation=CASE WHEN escalation='blocked' THEN escalation END,
               version=version+1 WHERE id=?""",
            (row[0],),
        )
    elif kind == "practice":
        practice.withdraw_on_restore(conn, row[1], row[0], now)
    elif kind == "memory":
        conn.execute(
            """UPDATE hako_memory_revisions SET state='deleted',state_version=state_version+1,
               decision_at=? WHERE id=? AND version=?""",
            (datetime.fromtimestamp(now, UTC).isoformat(), row[0], row[1]),
        )
    elif kind == "excerpt":
        discussion_excerpts.withdraw_grant(conn, row[1], row[2], row[0], now)
    elif kind == "guest":
        # The old recovery proof must not work after rotation or account binding.
        conn.execute(
            "UPDATE guest_identities SET recovery_hash='!invalid:'||user_id WHERE user_id=?",
            (row[0],),
        )
    elif kind == "speaker":
        conn.execute(
            """UPDATE presentation_choice SET willing=0,version=version+1,recorded_at=?
               WHERE member_id=? AND epoch=?""",
            (now, row[0], row[1]),
        )
    elif kind == "governance":
        conn.execute(
            "UPDATE governance_proposals SET status='stale',version=version+1 WHERE id=?", (row[0],)
        )
    elif kind == "discussion":
        conn.execute(
            "UPDATE discussion_proposals SET state='stale',version=version+1 WHERE id=?", (row[0],)
        )
    else:
        table = {
            "delegation": "governance_delegations",
            "invitation": "invitations",
            "export": "personal_data_exports",
            "package": "package_receipts",
        }[kind]
        bump = ",version=version+1" if kind == "delegation" else ""
        conn.execute(f"UPDATE {table} SET revoked_at=?{bump} WHERE id=?", (now, row[0]))


def reconcile(repo: Repository, registry: dict, now: int) -> None:
    """Apply a verified snapshot to the closed copy, in the deletion transaction."""
    conn = repo.connection
    original = conn.row_factory
    conn.row_factory = Row
    try:
        _tombstones(repo, registry)
        key = _key(conn)
        for name, hashes in _snapshot(conn, key, _AUTHORITY).items():
            current = set(registry["authority"][name])
            if not set(hashes) <= current or (
                name in {"moderation", "dissent", "canonical"} and set(hashes) != current
            ):
                raise ValueError(f"Restore requires a newer copy for {name}")
        refresh = set()
        packages = set()
        for kind, sql in _GRANTS.items():
            current = set(registry["permissions"][kind])
            for row in conn.execute(sql).fetchall():
                if _fingerprint(conn, key, kind, row) not in current:
                    _withdraw(conn, kind, row, now)
                    if kind in {"support", "practice"}:
                        refresh.add(row[1])
                    if kind == "package":
                        packages.add(row[1])
        for project in packages:
            package_delivery.refresh(conn, project, now)
        for project in refresh:
            work_support.refresh(conn, project, now)
            practice.refresh(conn, project, now)
        if conn.execute("PRAGMA user_version").fetchone()[0] >= 44:
            # Don't retain a derived answer or queue pointer from a closed backup.
            conn.execute("DELETE FROM mentor_overviews")
        hako_memory.clear_retired_text(conn)
        conn.execute("DELETE FROM sessions")
        _restore_usage(conn, key, registry["daily_usage"], now)
        # Never dispatch jobs from a backup or repeat a possibly charged attempt.
        conn.execute(
            """UPDATE ai_usage SET completed_at=?,outcome='unknown' WHERE completed_at IS NULL""",
            (now,),
        )
        conn.execute(
            """UPDATE ai_jobs SET state='stale',error_code='context_changed',finished_at=?,
               attempt_token=NULL,lease_until=NULL WHERE state IN ('running','queued')""",
            (now,),
        )
        conn.execute(
            """INSERT INTO privacy_revocations(kind,target,version,withdrawn_at)
               VALUES ('registry','restore',?,?) ON CONFLICT DO NOTHING""",
            (registry["issued_at_ns"], now),
        )
    finally:
        conn.row_factory = original
