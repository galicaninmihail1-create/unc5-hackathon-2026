"""Private help depth and actual tool constraints apply at the point of use."""

import sqlite3

import pytest
from test_auth import browser, register
from test_conversations import messages, send, spaces
from test_execution import materialize
from test_hako import run
from test_hako_assistance_runtime import assistance, guided
from test_hako_dialogue import context, request, setup_dialogue, state_url
from test_planning import create_app
from test_verification import require
from test_work_support import assign_child

from backend.database import store


def test_preference_and_self_report_are_private_scoped_and_change_prompt(settings):
    app, _, fake, worker = setup_dialogue(settings)
    with browser(app) as lead, browser(app) as member:
        register(lead, "lead")
        register(member, "member")
        path, _, (task, other) = materialize(lead, member=member, change=assign_child(lead))
        endpoint = path + "/skills/me/competence"
        selected = {"task_id": task["id"]}
        empty = require(lead.get(endpoint, params=selected), 200)
        assert empty["declaration"]["basis"] == "unknown"
        assert empty["assistance"]["depth"] == "clarify"
        private, team = [messages(path, spaces(lead, path)[k]) for k in ("private", "team")]
        first = require(send(lead, private, "before", "How do I start?", **selected), 201)
        job = require(request(lead, private, first), 202)
        choice = selected | dict(expected_version=0, familiarity="new", explicit_consent=True)
        assert lead.put(endpoint, json=choice | {"explicit_consent": False}).status_code == 422
        packages = path + "/work-packages"
        original = require(lead.post(packages, json=selected), 200)
        separate = require(lead.post(packages, json={"task_id": other["id"]}), 200)
        updated = require(lead.put(endpoint, json=choice), 200)
        assert lead.get(packages + "/" + original["package_id"]).status_code == 409
        assert require(lead.get(packages + "/" + separate["package_id"]), 200) == separate
        adapted = require(lead.post(packages, json=selected), 200)["manifest"]
        assert adapted["instructions"] != original["manifest"]["instructions"]
        assert "familiarity" not in str(adapted) and "declared_interest" not in str(adapted)
        assert updated["declaration"]["basis"] == "declared"
        assert not updated["confirmed_work"] and updated["assistance"]["depth"] == "explain"
        assert updated["assistance"]["show_key_concepts"]
        assert lead.put(endpoint, json=choice | {"depth": "hint"}).status_code == 409
        assert (
            require(member.get(endpoint, params=selected), 200)["declaration"]["basis"] == "unknown"
        )
        assert (
            require(lead.get(endpoint, params={"task_id": other["id"]}), 200)["declaration"][
                "version"
            ]
            == 0
        )
        run(worker)
        assert require(lead.get(state_url(private, job)), 200)["state"] == "stale"
        assert not fake.await_count
        require(
            lead.put(
                path + "/skills/me/tools/codex",
                json={"expected_version": 0, "access": "corporate", "availability": "exhausted"},
            ),
            200,
        )
        source = require(send(lead, private, "later", "How can I verify this?", **selected), 201)
        require(request(lead, private, source, "test"), 202)
        assert run(worker)
        data = context(fake.await_args.args[0])
        assert data["competence"]["assistance"]["depth"] == "explain"
        assert data["competence"]["assistance"]["remaining_seconds_at_request"] is not None
        assert data["tool_availability"][0]["access"] == "corporate"
        assert data["tool_availability"][0]["availability"] == "exhausted"
        fake.return_value = assistance("hint")
        for channel in (private, team):
            source = require(send(lead, channel, "brief", "Just a hint, please."), 201)
            require(
                guided(
                    lead, channel, source, "brief", purpose="work_help", mode="hint", **selected
                ),
                202,
            )
            assert run(worker)
            data = context(fake.await_args.args[0])
            if channel == private:
                assert data["competence"]["assistance"]["source"] == "request"
                assert data["competence"]["assistance"]["depth"] == "hint"
            else:
                assert {"competence", "tool_availability", "declared_profile"}.isdisjoint(data)
        require(
            lead.put(
                endpoint,
                json=choice | dict(expected_version=1, familiarity="unknown", depth="practice"),
            ),
            200,
        )
        setting = require(lead.get(endpoint, params=selected), 200)
        assert setting["assistance"]["source"] == "preference"
        assert not setting["assistance"]["show_key_concepts"]


def test_catalogue_and_manual_continuation_do_not_infer_tool_access(settings):
    with browser(create_app(settings)) as owner:
        register(owner, "owner")
        path, _, (task, _) = materialize(owner)
        url = path + "/skills/me"
        catalogue = require(owner.get(url + "/catalogue"), 200)
        assert {"video", "design", "chat", "coding", "research", "diagram", "testing"} == {
            r["category"] for r in catalogue
        }
        assert all(
            r["source"].startswith("https://") and r["checked_on"] and r["free_access"] == "unknown"
            for r in catalogue
        )

        def select(tool, availability="available", access="free", expected=200):
            return require(
                owner.put(
                    url + "/tools/" + tool,
                    json=dict(expected_version=0, availability=availability, access=access),
                ),
                expected,
            )

        assert not select("Local Demo")["listed"]
        assert select(" LOCAL  DEMO ")["id"] == "local demo"
        select("Qwen", expected=422)
        select("name@example", expected=422)
        select("Cursor", "exhausted")
        select("Claude Code", "limited", "paid")
        select("Codex")
        options = url + "/recommendations"
        query = {"task_id": task["id"], "activity": "coding"}
        assert require(owner.get(options, params=query), 200)["options"] == []
        view = require(owner.get(options, params=query | {"ai_permitted": True}), 200)
        assert [o["id"] for o in view["options"]] == ["codex", "claude-code"]
        assert "shared_quota" in view["checks"] and view["declared_free_option"]
        for tool, category, detail in [
            ("Inkscape", "design", "макета"),
            ("Kdenlive", "video", "длительность"),
        ]:
            pack = require(
                owner.post(path + "/work-packages", json={"task_id": task["id"], "tool": tool}), 200
            )
            instructions = pack["manifest"]["use"]
            assert (
                instructions["category"] == category and detail in instructions["instructions"][0]
            )
        args = {"kind": "continuation", "task_id": task["id"]}
        assert (
            owner.post(path + "/work-packages", json=args | {"tool": "Cursor"}).status_code == 409
        )
        assert (
            require(owner.post(path + "/work-packages", json=args), 200)["manifest"]["target"]
            == "manual"
        )


def test_v38_rollback_preserves_previous_tool_states(settings, monkeypatch):
    with monkeypatch.context() as legacy:
        legacy.setattr(store, "SCHEMA_VERSION", 37)
        app = create_app(settings)
        with browser(app) as owner:
            register(owner, "legacy")
            path, _, _ = materialize(owner)
            require(
                owner.put(
                    path + "/skills/me/tools/codex",
                    json={"expected_version": 0, "access": "free", "availability": "available"},
                ),
                200,
            )
    db = app.state.auth.database
    with monkeypatch.context() as failure:
        failure.setattr(store, "LEARNING_SCHEMA", (*store.LEARNING_SCHEMA, "INVALID SQL"))
        with pytest.raises(sqlite3.OperationalError):
            db.initialize()
    with db.transaction() as repo:
        c = repo.connection
        assert c.execute("PRAGMA user_version").fetchone() == (37,)
        assert not c.execute(
            "SELECT 1 FROM sqlite_schema WHERE name='practice_sessions'"
        ).fetchone()
        assert c.execute("SELECT tool_id,access FROM hako_tool_profiles").fetchone() == (
            "codex",
            "free",
        )
    db.initialize()
    db.initialize()
    with db.transaction() as repo:
        c = repo.connection
        assert c.execute("PRAGMA user_version").fetchone()[0] == store.SCHEMA_VERSION
        assert c.execute("SELECT tool_id,access,version FROM hako_tool_profiles").fetchone() == (
            "codex",
            "free",
            1,
        )
        assert c.execute("PRAGMA quick_check").fetchone() == ("ok",)
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
