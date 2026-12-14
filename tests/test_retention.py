"""DR-018. Clean short-lived material without rewriting or trusting historical output."""

import json
import sqlite3
from time import time

import pytest
from test_auth import browser, register
from test_conversations import get_history, messages, require, spaces
from test_discussion_dialogue import answer, group_for, group_message
from test_external_handoff import authorized
from test_external_projection import grant, own_consent, permit
from test_external_revocation import ask, export_history, published, revoked, synthetic
from test_hako import run
from test_hako_dialogue import context, setup_dialogue
from test_lobby import joined
from test_memberships import create

from backend.account_lifecycle import cleanup_transient_data
from backend.ai.case_analysis import AnalysisReply
from backend.database import store

DAY = 86400


def snapshot(db):
    with db.transaction() as repo:
        c = repo.connection
        tables = c.execute(
            "SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        return {
            name: (
                c.execute(f'PRAGMA table_info("{name}")').fetchall(),
                c.execute(f'SELECT * FROM "{name}"').fetchall(),
            )
            for (name,) in tables
        }


def test_v43_rollback_repeated_upgrade_preserves_all_existing_rows(settings, monkeypatch):
    with monkeypatch.context() as legacy:
        legacy.setattr(store, "SCHEMA_VERSION", 42)
        with authorized(settings) as (jobs, lead, path, url, job, reply):
            db = jobs.database
            assert run(synthetic(jobs, reply))
            published(lead, url, job)
            export_history(lead, path, "receipt")
        before = snapshot(db)
        assert len(before) == 119
        assert before["ai_jobs"][1] and before["external_processing_receipts"][1]
    with monkeypatch.context() as fault:
        fault.setattr(store, "RETENTION_SCHEMA", (*store.RETENTION_SCHEMA, "INVALID DDL"))
        with pytest.raises(sqlite3.OperationalError):
            db.initialize()
    with db.transaction() as repo:
        c = repo.connection
        assert c.execute("PRAGMA user_version").fetchone() == (42,)
        assert not c.execute(
            "SELECT name FROM sqlite_schema WHERE name LIKE 'privacy_%'"
        ).fetchall()
    assert before == snapshot(db)
    for _ in range(2):
        with monkeypatch.context() as v43:
            v43.setattr(store, "SCHEMA_VERSION", 43)
            db.initialize()
        current = snapshot(db)
        assert {k: current[k] for k in before} == before
        additions = current.keys() - before.keys()
        assert additions == {"retained_history_proofs", "security_audit", "privacy_revocations"}
        assert not any(current[name][1] for name in additions)
        with db.transaction() as repo:
            assert repo.connection.execute("PRAGMA user_version").fetchone() == (43,)
            assert repo.connection.execute("PRAGMA quick_check").fetchall() == [("ok",)]
            assert not repo.connection.execute("PRAGMA foreign_key_check").fetchall()


@pytest.mark.parametrize("kind", ["private", "team"])
def test_pruning_preserves_transitive_history_and_rechecks_consent(settings, kind):
    app, jobs, reply, local = setup_dialogue(settings)
    at = int(time())
    jobs.clock = lambda: at
    db = jobs.database
    with browser(app) as lead, browser(app) as peer:
        register(lead, "lead")
        register(peer, "peer")
        path = create(lead)
        joined(lead, peer, path)
        url = messages(path, spaces(lead, path)[kind])
        reader = peer if kind == "team" else lead
        permit(lead, path)
        own_consent(lead, path)
        root = ask(lead, url, "root")
        grant(lead, path, root, minutes=48 * 60)
        assert run(synthetic(jobs, reply))
        first = published(lead, url, root)
        child = ask(lead, url, "derived")
        reply.return_value = AnalysisReply('{"body":"Child verified"}')
        assert run(local)
        second = published(lead, url, child)
        assert "Synthetic Hako answer" in str(context(reply.await_args.args[0]))
        with db.transaction() as repo:
            seal = repo.connection.execute(
                "SELECT external_seal FROM ai_jobs WHERE id=?", (root["id"],)
            ).fetchone()[0]
        assert seal
        assert cleanup_transient_data(db, at + DAY - 1)["ai_context"] == 0
        assert cleanup_transient_data(db, at + DAY)["ai_context"] == 2
        assert cleanup_transient_data(db, at + DAY)["ai_context"] == 0
        with db.transaction() as repo:
            rows = repo.connection.execute(
                """SELECT j.input,p.origin_hash,p.receipt_hash,j.external_seal
                   FROM ai_jobs j JOIN retained_history_proofs p ON p.job_id=j.id
                   ORDER BY j.external_seal IS NULL"""
            ).fetchall()
            assert len(rows) == 2
            assert rows[0][2] and rows[0][3] == seal
            assert rows[1][2:] == (None, None)
            for raw, origin, _, _ in rows:
                assert len(origin) == 64
                assert not {"projection_digest", "help_request", "source_time"}.intersection(
                    json.loads(raw)
                )
        assert published(lead, url, root) == first and published(lead, url, child) == second
        assert {first, second} <= {m["id"] for m in get_history(reader, url)["messages"]}
        later = ask(lead, url, "after-cleanup")
        assert run(local)
        assert "Child verified" in str(context(reply.await_args.args[0]))
        third = published(lead, url, later)
        own_consent(lead, path, version=1, allow=False)
        own_consent(lead, path, version=2)
        for item in (root, child, later):
            revoked(lead, url, item)
        assert not {first, second, third}.intersection(
            m["id"] for m in get_history(reader, url)["messages"]
        )


@pytest.mark.parametrize(
    "damage",
    ["current_origin", "old_fingerprint", "removed_receipt", "invalidated", "missing_proof"],
)
def test_pruning_never_upgrades_untrusted_origins(settings, damage):
    with authorized(settings) as (jobs, lead, path, url, job, reply):
        db = jobs.database
        assert run(synthetic(jobs, reply))
        response = published(lead, url, job)
        with db.transaction(write=True) as repo:
            if damage == "old_fingerprint":
                repo.connection.execute("UPDATE ai_jobs SET fingerprint='unverified'")
            if damage == "removed_receipt":
                repo.connection.execute("DELETE FROM external_processing_receipts")
        if damage == "invalidated":
            own_consent(lead, path, version=1, allow=False)
        assert cleanup_transient_data(db, int(jobs.clock()) + DAY)["ai_context"] == 1
        with db.transaction(write=True) as repo:
            if damage == "current_origin":
                repo.connection.execute("UPDATE ai_jobs SET input=json_set(input,'$.epoch',192)")
            elif damage == "missing_proof":
                repo.connection.execute("DELETE FROM retained_history_proofs")
            else:
                assert not repo.connection.execute(
                    "SELECT 1 FROM retained_history_proofs"
                ).fetchone()
        assert response not in str(get_history(lead, url))
        revoked(lead, url, job)


def test_group_history_still_verifies_retained_origin(settings):
    app, jobs, _, worker = setup_dialogue(settings)
    with browser(app) as lead, browser(app) as peer:
        register(lead, "lead")
        register(peer, "peer")
        _, group = group_for(lead, peer)
        source = group_message(lead, group, "q", "What would resolve the blocker?")
        job = require(answer(lead, group, source), 202)
        assert run(worker)
        response = published(lead, group + "/messages", job)
        assert cleanup_transient_data(jobs.database, int(jobs.clock()) + DAY)["ai_context"] == 1
        assert response in str(require(peer.get(group + "/messages")))
        with jobs.database.transaction(write=True) as repo:
            repo.connection.execute("DELETE FROM retained_history_proofs")
        assert response not in str(require(peer.get(group + "/messages")))


def test_minimal_audit_and_technical_expiry_boundaries(settings):
    with authorized(settings) as (jobs, lead, path, url, job, reply):
        now = int(jobs.clock())
        assert run(synthetic(jobs, reply))
        with jobs.database.transaction(write=True) as repo:
            c = repo.connection
            assert [r[1] for r in c.execute("PRAGMA table_info(security_audit)")] == [
                "id",
                "event",
                "occurred_at",
            ]
            events = {e for (e,) in c.execute("SELECT event FROM security_audit")}
            assert {"session_created", "permission_created"} <= events
            c.execute("UPDATE security_audit SET occurred_at=?", (now,))
            count = c.execute("SELECT COUNT(*) FROM security_audit").fetchone()[0]
            c.execute(
                """INSERT INTO ai_usage (id,job_id,attempt_token,purpose,reserved_at)
             VALUES ('discarded',NULL,'orphan','generate',?)""",
                (now,),
            )
        assert cleanup_transient_data(jobs.database, now + 30 * DAY - 1)["ai_usage"] == 0
        assert cleanup_transient_data(jobs.database, now + 30 * DAY)["ai_usage"] == 2
        assert cleanup_transient_data(jobs.database, now + 90 * DAY - 1)["security_audit"] == 0
        assert cleanup_transient_data(jobs.database, now + 90 * DAY)["security_audit"] == count
        assert cleanup_transient_data(jobs.database, now + 90 * DAY)["security_audit"] == 0
