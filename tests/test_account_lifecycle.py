"""Account deletion and restoration use synthetic data in disposable SQLite files."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from sqlite3 import OperationalError
from threading import Event

import pytest
from test_auth import PASSWORD, ROOT, browser, credentials, register
from test_conversations import messages, require, send, spaces
from test_governance import action, command, offer, votes
from test_hako_dialogue import setup_dialogue
from test_hako_memory_runtime import decide, propose
from test_lobby import joined, save_skills
from test_memberships import create

from backend.account_lifecycle import FORMAT, apply_registry, export_registry
from backend.database import store

ACCOUNT = ROOT + "/auth/me"
DELETE = ROOT + "/auth/account"
DELETE_BODY = {"password": PASSWORD, "confirm_deletion": True}


def test_deletion_revokes_sessions_and_restored_copy_with_shared_history_intact(settings, tmp_path):
    app, jobs, fake, worker = setup_dialogue(settings)
    db = jobs.database
    recovered = store.Database(str(tmp_path / "restored.sqlite3"))
    with browser(app) as lead, browser(app) as member, browser(app) as second:
        register(lead, "lead")
        actor = register(member, "member").json()["id"]
        require(second.post(ROOT + "/auth/login", json=credentials("member")))
        path = create(lead)
        membership = joined(lead, member, path)["id"]
        threads = spaces(member, path)
        private, team = messages(path, threads["private"]), messages(path, threads["team"])
        entry, source = propose(member, path, private, fake, worker)
        require(decide(member, path, entry, "accept", "save-private"))
        require(send(member, team, "shared", "Shared work survives."), 201)
        require(save_skills(member, path, private_constraints="Private synthetic marker"))
        receipt = require(
            command(member, path + "/data/exports", "export", format="json", explicit_consent=True),
            201,
        )
        assert require(member.get(ACCOUNT + "/deletion-impact")) == []
        with closing(db.connect()) as original, closing(recovered.connect()) as backup:
            original.backup(backup)

        assert (
            member.request("DELETE", DELETE, json=DELETE_BODY | {"password": "no"}).status_code
            == 401
        )
        assert (
            member.request("DELETE", DELETE, json=DELETE_BODY | {"confirm_deletion": 1}).status_code
            == 422
        )
        require(second.get(ACCOUNT))
        assert member.request("DELETE", DELETE, json=DELETE_BODY).status_code == 204
        assert second.get(ACCOUNT).status_code == 401
        assert second.get(f"{path}/data/exports/{receipt['export_id']}/download").status_code == 401
        assert member.post(ROOT + "/auth/login", json=credentials("member")).status_code == 401
        assert require(lead.get(team))["messages"][0]["body"] == "Shared work survives."
        assert lead.get(private).status_code == 404

    ledger = export_registry(db)
    assert ledger["accounts"][0]["user_id"] == actor and ledger["format"] == FORMAT
    with recovered.transaction() as repo:
        assert repo.connection.execute(
            "SELECT id FROM chat_messages WHERE id=?", (source["id"],)
        ).fetchone()
    with pytest.raises(ValueError):
        apply_registry(
            recovered,
            ledger | {"accounts": [*ledger["accounts"], {"user_id": actor, "deleted_at": True}]},
        )
    assert apply_registry(recovered, ledger) == 1
    assert apply_registry(recovered, ledger) == 1
    for candidate in (db, recovered):
        with candidate.transaction() as repo:
            conn = repo.connection
            assert not conn.execute("SELECT 1 FROM sessions WHERE user_id=?", (actor,)).fetchall()
            assert conn.execute(
                "SELECT display_name,password_hash FROM users WHERE id=?", (actor,)
            ).fetchone() == ("Удалённый участник", "")
            assert conn.execute(
                "SELECT state FROM project_memberships WHERE id=?", (membership,)
            ).fetchone() == ("left",)
            assert not conn.execute(
                "SELECT 1 FROM chat_threads WHERE owner_id=?", (membership,)
            ).fetchall()
            assert not conn.execute(
                "SELECT 1 FROM hako_memory_revisions WHERE member_id=?", (membership,)
            ).fetchall()
            assert not conn.execute(
                "SELECT 1 FROM skill_profiles WHERE membership_id=?", (membership,)
            ).fetchall()
            assert not conn.execute(
                "SELECT 1 FROM personal_data_exports WHERE member_id=?", (membership,)
            ).fetchall()
            assert conn.execute("PRAGMA quick_check").fetchone() == ("ok",)
            assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_owner_can_transfer_or_seal_a_project_before_account_deletion(settings):
    app, jobs, _, _ = setup_dialogue(settings)
    with browser(app) as owner, browser(app) as member:
        register(owner, "owner")
        successor = register(member, "successor").json()["id"]
        sealed, continuing = create(owner, "Will be sealed"), create(owner, "Continues")
        sealed_member = joined(owner, member, sealed)["id"]
        successor_member = joined(owner, member, continuing)["id"]
        governance = continuing + "/governance"
        lead = offer(
            owner,
            governance,
            "lead",
            "mode",
            {"mode": "teamlead", "leader_id": successor_member, "reason": "Agreed handoff"},
        )
        assert (
            action(member, governance, lead, "responsibility", "take-lead")["status"] == "accepted"
        )
        # Administrative control still belongs to the owner until a separate vote.
        assert require(member.get(governance))["owner_id"] != successor
        transfer = offer(
            owner,
            governance,
            "transfer",
            "ownership",
            {"recipient_id": successor_member, "reason": "Explicit ownership handoff"},
        )
        transfer = votes([owner, member], governance, transfer, ["yes", "yes"], "handoff")
        assert action(member, governance, transfer, "responsibility", "own")["status"] == "accepted"
        assert require(member.get(governance))["owner_id"] == successor
        impact = require(owner.get(ACCOUNT + "/deletion-impact"))
        assert impact == [
            {
                "project_id": sealed.rsplit("/", 1)[-1],
                "transfer_ownership": True,
                "transfer_lead": True,
            }
        ]
        assert owner.request("DELETE", DELETE, json=DELETE_BODY).status_code == 204
        assert member.get(sealed).status_code == 404
        assert require(member.get(governance))["owner_id"] == successor
        with jobs.database.transaction(write=True) as repo:
            stored = repo.connection.execute(
                "SELECT project_id FROM project_sealed_archives"
            ).fetchall()
            assert stored == [(impact[0]["project_id"],)]
            with pytest.raises(store.sqlite3.IntegrityError, match="protected project archive"):
                repo.connection.execute(
                    "UPDATE project_memberships SET role='teamlead' WHERE id=?", (sealed_member,)
                )


def test_login_that_verified_before_deletion_cannot_issue_a_session(settings, monkeypatch):
    app, jobs, _, _ = setup_dialogue(settings)
    ready, proceed = Event(), Event()
    auth = app.state.auth
    with browser(app) as owner, browser(app) as login, ThreadPoolExecutor(max_workers=1) as pool:
        actor = register(owner, "owner").json()["id"]
        hasher = auth.hasher

        class PausedVerification:
            def verify(self, encoded, password):
                verified = hasher.verify(encoded, password)
                ready.set()
                assert proceed.wait(5)
                return verified

        monkeypatch.setattr(auth, "hasher", PausedVerification())
        pending = pool.submit(login.post, ROOT + "/auth/login", json=credentials("owner"))
        try:
            if not ready.wait(5):
                pending.result(timeout=1)
                pytest.fail("Login did not pause after checking the password")
            assert (
                apply_registry(
                    jobs.database,
                    {"format": FORMAT, "accounts": [{"user_id": actor, "deleted_at": 1800000000}]},
                )
                == 1
            )
        finally:
            proceed.set()
        assert pending.result(timeout=5).status_code == 401
        assert login.get(ACCOUNT).status_code == 401


def test_lifecycle_v26_ddl_rollback(settings, monkeypatch):
    db = store.Database(settings.database_path)
    with monkeypatch.context() as old:
        old.setattr(store, "SCHEMA_VERSION", 26)
        db.initialize()
    with monkeypatch.context() as broken:
        broken.setattr(
            store, "ACCOUNT_LIFECYCLE_SCHEMA", (store.ACCOUNT_LIFECYCLE_SCHEMA[0], "CREATE TABLE")
        )
        with pytest.raises(OperationalError):
            db.initialize()
    with db.transaction() as repo:
        conn = repo.connection
        assert conn.execute("PRAGMA user_version").fetchone() == (26,)
        assert not conn.execute(
            "SELECT name FROM sqlite_master WHERE name='account_tombstones'"
        ).fetchone()
    db.initialize()
    with db.transaction() as repo:
        assert repo.connection.execute("PRAGMA user_version").fetchone() == (43,)
        assert repo.connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_cleanup_respects_expiry_and_keeps_revocation_provenance(settings):
    import json
    from time import time

    from test_hako import run
    from test_hako_memory_runtime import answer, start

    from backend.account_lifecycle import cleanup_transient_data

    app, jobs, fake, worker = setup_dialogue(settings)
    jobs.clock = time
    with browser(app) as lead:
        register(lead, "lead")
        path = create(lead)
        url = messages(path, spaces(lead, path)["private"])
        item, _ = propose(lead, path, url, fake, worker)
        require(decide(lead, path, item, "accept", "save"), 200)
        fake.return_value = answer()
        _, completed = start(lead, url, "complete", "Python advice")
        assert run(worker)
        _, active = start(lead, url, "active", "Python follow up")
        receipt = require(
            command(lead, path + "/data/exports", "export", format="json", explicit_consent=True),
            201,
        )
        recorded = int(jobs.clock())
        assert cleanup_transient_data(jobs.database, recorded)["exports"] == 0
        data = cleanup_transient_data(jobs.database, recorded + 31 * 86400)
        assert data["exports"] == 1 and data["ai_usage"] > 0 and data["ai_context"] > 0
        assert lead.get(f"{path}/data/exports/{receipt['export_id']}/download").status_code == 404
        assert cleanup_transient_data(jobs.database, recorded + 31 * 86400) == dict.fromkeys(
            data, 0
        )
        with jobs.database.transaction() as repo:
            conn = repo.connection
            for job in (completed, active):
                input_ = json.loads(
                    conn.execute("SELECT input FROM ai_jobs WHERE id=?", (job["id"],)).fetchone()[0]
                )
                assert input_["memory_refs"]
                assert ("projection_digest" in input_) == (job == active)
                assert ("source_time" in input_) == (job == active)
