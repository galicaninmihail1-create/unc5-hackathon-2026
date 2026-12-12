from test_auth import browser, register
from test_conversations import messages, require, send, spaces
from test_execution import add, decision, materialize, resolve, route
from test_hako import run
from test_hako_dialogue import context, request, setup_dialogue, state_url
from test_lobby import save_skills
from test_memberships import create

from backend.ai.hako_tools import resolve_tool


def test_private_profile_reprojects_and_normalizes_declared_tools(settings):
    app, _, fake, worker = setup_dialogue(settings)
    assert resolve_tool("  Ｃｈａｔ   GPT ") == "chatgpt"
    assert resolve_tool(" Claude\tCode ") == "claude-code"
    assert resolve_tool("Qwen") is None
    with browser(app) as lead:
        register(lead, "lead")
        path = create(lead)
        require(
            save_skills(
                lead,
                path,
                technical_level="beginner",
                development_tools=["КОДЕКС", "codex", "Claude Code", "Unknown private tool"],
                private_constraints="Private personal circumstances",
            )
        )
        threads = spaces(lead, path)
        private = messages(path, threads["private"])
        team = messages(path, threads["team"])
        source = require(send(lead, private, "question", "Explain the next step"), 201)
        stale_job = require(request(lead, private, source, "old"), 202)
        require(
            save_skills(
                lead,
                path,
                version=1,
                technical_level="intermediate",
                programming_languages=["Python", "Ruby"],
                development_tools=["КОДЕКС", "codex", "Unknown private tool"],
            )
        )
        run(worker)
        assert require(lead.get(state_url(private, stale_job)))["state"] == "stale"
        assert fake.await_count == 0

        source = require(send(lead, private, "new", "How do I validate this in Python?"), 201)
        require(request(lead, private, source, "new"), 202)
        assert run(worker)
        profile = context(fake.await_args.args[0])["declared_profile"]
        assert profile == {
            "technical_experience": {"kind": "declared", "level": "intermediate"},
            "tools": [{"id": "codex", "kind": "declared", "availability": "unknown"}],
            "languages": [{"name": "python", "kind": "declared"}],
        }

        source = require(send(lead, team, "team", "Can we verify this?"), 201)
        require(request(lead, team, source, "team"), 202)
        assert run(worker)
        assert "declared_profile" not in context(fake.await_args.args[0])


def test_private_diagnosis_tracks_blocker_resolution_without_completing_task(settings):
    app, _, fake, worker = setup_dialogue(settings)
    with browser(app) as lead:
        register(lead, "lead")
        path, _, (task, _) = materialize(lead)
        endpoint = route(path, task)
        require(decision(lead, endpoint, "start", 1))
        blocked = require(add(lead, endpoint, 2, "Reported technical issue"), 200)
        blocker = blocked["execution"]["blockers"][0]["id"]
        private = messages(path, spaces(lead, path)["private"])
        source = require(
            send(lead, private, "question", "What can I check?", task_id=task["id"]), 201
        )
        require(request(lead, private, source), 202)
        assert run(worker)
        diagnosis = context(fake.await_args.args[0])["task_diagnosis"]
        assert diagnosis["active_blockers"] == [{"kind": "technical", "basis": "manual"}]
        assert diagnosis["help_strategy"] == "investigate"
        assert diagnosis["suggested_checks"][0]["kind"] == "reported_blocker"

        source = require(send(lead, private, "pending", "What remains?", task_id=task["id"]), 201)
        job = require(request(lead, private, source, "pending"), 202)
        assert require(resolve(lead, endpoint, blocker, 3))["status"] == "in_progress"
        run(worker)
        assert require(lead.get(state_url(private, job)))["state"] == "stale"
        assert fake.await_count == 1
        source = require(
            send(lead, private, "resolved", "How can I verify that?", task_id=task["id"]), 201
        )
        require(request(lead, private, source, "resolved"), 202)
        assert run(worker)
        diagnosis = context(fake.await_args.args[0])["task_diagnosis"]
        assert diagnosis["active_blockers"] == []
        assert diagnosis["resolved_blocker_kinds"] == ["technical"]
        assert diagnosis["help_strategy"] == "verify_resolution"
        assert require(lead.get(endpoint))["status"] == "in_progress"


def test_private_attempt_is_retained_and_never_promoted_to_fact(settings):
    from datetime import UTC, datetime

    import pytest
    from test_lobby import joined

    from backend.services import hako_diagnostics
    from backend.services.errors import DomainError

    settings_app, jobs, fake, worker = setup_dialogue(settings)
    db = jobs.database
    with browser(settings_app) as lead, browser(settings_app) as other:
        actor = register(lead, "lead").json()["id"]
        other_actor = register(other, "other").json()["id"]
        path, _, (task, _) = materialize(lead)
        joined(lead, other, path)
        endpoint = route(path, task)
        project = path.rsplit("/", 1)[-1]
        stamp = datetime(2026, 12, 11, 6, tzinfo=UTC)
        record = hako_diagnostics.AttemptWrite(
            expected_task_version=task["version"],
            hypothesis="Local cache may be stale",
            attempted_check="Compared the two saved revisions",
            outcome="not_reproduced",
        )
        with db.transaction(write=True) as repo:
            conn = repo.connection
            attempt = hako_diagnostics.record_attempt(
                conn,
                project,
                actor,
                task["id"],
                "attempt",
                record,
                now=stamp,
            )
            assert (
                hako_diagnostics.record_attempt(
                    conn,
                    project,
                    actor,
                    task["id"],
                    "attempt",
                    record,
                    now=stamp,
                )
                == attempt
            )
            with pytest.raises(DomainError, match="найти"):
                hako_diagnostics.record_attempt(
                    conn,
                    project,
                    other_actor,
                    task["id"],
                    "attempt",
                    record,
                    now=stamp,
                )
        db.initialize()

        own = messages(path, spaces(lead, path)["private"])
        own_message = require(
            send(lead, own, "mine", "Which check is next?", task_id=task["id"]), 201
        )
        require(request(lead, own, own_message), 202)
        assert run(worker)
        assert context(fake.await_args.args[0])["task_diagnosis"]["reported_attempts"] == [
            {
                "kind": "reported_attempt",
                "hypothesis": record.hypothesis,
                "attempted_check": record.attempted_check,
                "outcome": record.outcome,
            }
        ]

        private = messages(path, spaces(other, path)["private"])
        other_message = require(
            send(other, private, "other", "What did we establish?", task_id=task["id"]), 201
        )
        require(request(other, private, other_message), 202)
        assert run(worker)
        assert "task_diagnosis" not in context(fake.await_args.args[0])
        assert require(lead.get(endpoint))["status"] == task["status"]


def test_v20_diagnostic_migration_rolls_back_cleanly(settings, monkeypatch):
    from sqlite3 import OperationalError

    import pytest
    from test_cases import upload

    from backend.database import store
    from backend.database.store import Database

    db = Database(settings.database_path)
    app, _, _, _ = setup_dialogue(settings)
    with monkeypatch.context() as patch:
        patch.setattr(store, "SCHEMA_VERSION", 19)
        with browser(app) as lead:
            register(lead, "lead")
            path = create(lead)
            require(upload(lead, path, "before.txt", b"v19 data before diagnostics"), 201)
    with monkeypatch.context() as patch:
        patch.setattr(store, "DIAGNOSTIC_SCHEMA", (*store.DIAGNOSTIC_SCHEMA, "INVALID DDL"))
        with pytest.raises(OperationalError):
            db.initialize()
    with db.transaction() as repo:
        conn = repo.connection
        assert conn.execute("PRAGMA user_version").fetchone() == (19,)
        assert (
            conn.execute(
                "SELECT name FROM sqlite_schema WHERE name='hako_diagnostic_attempts'"
            ).fetchone()
            is None
        )
    db.initialize()
    db.initialize()
    with db.transaction() as repo:
        conn = repo.connection
        assert conn.execute("PRAGMA user_version").fetchone() == (26,)
        assert conn.execute("SELECT original FROM case_versions").fetchone() == (
            b"v19 data before diagnostics",
        )
        assert conn.execute("PRAGMA quick_check").fetchone() == ("ok",)
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()
