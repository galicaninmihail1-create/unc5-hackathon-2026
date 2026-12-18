"""Regressions for the BE-008 final consistency and access audit."""

import json
import sqlite3

import pytest
from test_auth import COOKIE, browser, credentials, register
from test_execution import add, materialize, route
from test_lobby import save_skills
from test_planning import create_app
from test_sync import cards, feed, snapshot
from test_verification import require

from backend.database.store import Database
from backend.services import sync_feed, sync_publish
from backend.services.work_chapters import chapters_view
from backend.services.work_state import _placement


def test_mentor_snapshot_and_feed_only_disclose_assigned_scope(settings):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as member, browser(app) as mentor:
        for actor, name in ((lead, "lead"), (member, "hiddenmember"), (mentor, "mentor")):
            register(actor, name)

        def edit(path, _, __, plan):
            roster = {row["role"]: row["id"] for row in lead.get(path + "/members").json()}
            plan["tasks"][1].update(
                confirmation_policy="reviewer", reviewer_membership_id=roster["mentor"]
            )

        path, _, (root, child) = materialize(lead, member=member, mentor=mentor, change=edit)
        endpoint = path + "/mentor/summary"
        detail = mentor.get(endpoint, params={"task_id": child["id"]})
        summary = require(detail, 200)
        assert detail.headers["cache-control"] == "no-store"
        assert summary["scope"] == "task"
        assert summary["items"][0]["task_id"] == child["id"]
        assert root["id"] not in json.dumps(summary)
        assert mentor.get(endpoint, params={"task_id": root["id"]}).status_code == 404
        assert member.get(endpoint, params={"task_id": child["id"]}).status_code == 404
        baseline = snapshot(mentor, path)
        assert list(cards(baseline)) == [child["id"]]
        assert [p["membership_id"] for p in baseline["work"]["world"]["participants"]] == [
            baseline["access"]["membership_id"]
        ]
        assert root["id"] not in json.dumps(baseline)
        assert "hiddenmember" not in json.dumps(baseline)
        assert cards(baseline)[child["id"]]["milestone_id"] is None
        member_cursor = snapshot(member, path)["cursor"]
        assert feed(mentor, path, member_cursor)["reason"] == "cursor_invalid"

        with Database(settings.database_path).transaction() as repo:
            legacy = sync_feed.decode_cursor(repo.connection, "project-events", baseline["cursor"])
            legacy[0] = 1
            old_cursor = sync_feed.encode_cursor(repo.connection, "project-events", legacy)
        assert feed(mentor, path, old_cursor)["reason"] == "scope_changed"
        before = baseline["cursor"]
        add(lead, route(path, child), 1, "Local setup").raise_for_status()
        events = feed(mentor, path, before)["events"]
        assert any(
            row["kind"] == "plan_task_blocker_added" and row["object_id"] == child["id"]
            for row in events
        )
        updated = snapshot(mentor, path)
        assert len(cards(updated)[child["id"]]["blockers"]) == 2

        save_skills(member, path, 1, private_constraints="hidden private text").raise_for_status()
        changes = feed(mentor, path, updated["cursor"])["events"]
        assert changes
        assert all(row["actor_id"] is None and row["object_id"] is None for row in changes)
        assert "hidden private text" not in json.dumps(changes)


def test_empty_mandatory_testing_does_not_finish_chapter():
    from backend.services.work_chapters import launch_chapters

    basis = {
        "team_confirmation": "unconfirmed",
        "requirements_revision_id": None,
        "preliminary_roles_id": None,
        "case_version_id": None,
        "effective_case_version_id": None,
        "selected_concept_id": None,
        "refined_roles_id": None,
        "passport_id": None,
        "ready_for_planning": False,
        "plan_id": "plan",
        "plan_needs_review": False,
        "active_participants": 1,
        "defense_at": None,
    }
    lobby = {
        "launch": dict.fromkeys(
            ("preliminary_roles", "concepts", "refined_roles", "passport"), "missing"
        )
        | {"has_concepts": False},
        "missing_event_fields": ["submission_deadline"],
        "members": [],
        "composition_conditions": [],
        "case_status": "missing",
        "has_requirements_draft": False,
        "has_case_proposals": False,
    }
    task = {
        "id": "optional",
        "phase": "testing",
        "required": False,
        "status": "todo",
        "execution": {"blockers": []},
    }
    assert "planning" in launch_chapters(lobby, basis, None)
    testing = next(
        row
        for row in chapters_view(lobby, basis, None, [task], [], {}, restricted=False)
        if row["id"] == "testing"
    )
    assert testing["state"] == "available"


def test_reapproval_does_not_reinvalidate_already_stale_scenarios():
    with sqlite3.connect(":memory:") as conn:
        conn.execute("""CREATE TABLE technical_revisions
                     (id TEXT, project_id TEXT, resource_id TEXT, data TEXT, kind TEXT,
                      state TEXT, version INTEGER, approved_at TEXT)""")
        contract = json.dumps(
            {"task_ids": [], "owner_id": "owner", "providers": [], "consumers": []}
        )
        scenario = json.dumps(
            {"contract_revisions": ["v1"], "task_ids": ["task"], "owner_id": "other"}
        )
        conn.executemany(
            "INSERT INTO technical_revisions VALUES (?,?,?,?,?,?,?,?)",
            [
                ("v1", "project", "interface", contract, "contract", "superseded", 1, "2026-01-01"),
                ("v2", "project", "interface", contract, "contract", "superseded", 2, "2026-01-02"),
                ("v3", "project", "interface", contract, "contract", "approved", 3, "2026-01-03"),
                (
                    "scenario-v1",
                    "project",
                    "scenario",
                    scenario,
                    "scenario",
                    "approved",
                    1,
                    "2026-01-01",
                ),
            ],
        )
        assert sync_publish._contract_impact(conn, "project", "v2")[2] == ["scenario"]
        assert sync_publish._contract_impact(conn, "project", "v3")[2] == []


def test_pending_review_precedes_previously_confirmed_milestone():
    result = _placement([], None, None, "old-milestone", True, waiting_for_review=True)
    assert result["placement"] == "waiting"
    assert result["placement_reason"] == "task_awaiting_review"
    assert result["last_confirmed_milestone_id"] == "old-milestone"


def test_same_account_can_use_two_independent_cookies_and_rotate_one(settings):
    app = create_app(settings)
    with browser(app) as first, browser(app) as second, browser(app) as old:
        register(first, "owner")
        path = (
            "/api/v1/projects/"
            + require(first.post("/api/v1/projects", json={"name": "Sync"}), 201)["id"]
        )
        require(second.post("/api/v1/auth/login", json=credentials("owner")), 200)
        prior = first.cookies[COOKIE]
        assert prior != second.cookies[COOKIE]
        cursor = snapshot(first, path)["cursor"]
        assert feed(second, path, cursor)["resync_required"] is False
        old.cookies.set(COOKIE, prior, domain="testserver.local", path="/")
        require(first.post("/api/v1/auth/login", json=credentials("owner")), 200)
        assert old.get(path + "/events", params={"after": cursor}).status_code == 401
        assert second.get(path + "/snapshot").status_code == 200


@pytest.mark.parametrize("fail_after", [1, 2, 3])
def test_failure_after_partial_publication_rolls_back_domain_and_channels(
    settings, monkeypatch, fail_after
):
    app = create_app(settings)
    with browser(app) as lead:
        register(lead, "lead")
        path, _, (task, _) = materialize(lead)
        baseline = snapshot(lead, path)
        original = sync_publish.publish
        calls = 0

        def failed(*args, **kwargs):
            nonlocal calls
            calls += 1
            result = original(*args, **kwargs)
            if calls == fail_after:
                raise sqlite3.OperationalError("simulated failure after event write")
            return result

        url = route(path, task)
        with monkeypatch.context() as patch:
            patch.setattr(sync_publish, "publish", failed)
            if fail_after == 3:
                # The review-independent team event and its own lead notice are two writes.
                # Force a failure after that notice has been inserted to cover this boundary.
                def fail_notice(*args, **kwargs):
                    raise sqlite3.OperationalError("simulated failure after inbox write")

                original_notify = sync_publish._notify

                def notify(*args, **kwargs):
                    original_notify(*args, **kwargs)
                    fail_notice()

                patch.setattr(sync_publish, "_notify", notify)
            assert add(lead, url, 1, "Fixture obstruction", key="stable-key").status_code == 503
        current = snapshot(lead, path)
        assert current["cursor"] == baseline["cursor"]
        assert current["notifications_unread"] == baseline["notifications_unread"]
        assert cards(current)[task["id"]] == cards(baseline)[task["id"]]
        require(add(lead, url, 1, "Fixture obstruction", key="stable-key"), 200)


def test_exact_retention_boundary_and_empty_polling_skip_projection(settings, monkeypatch):
    from uuid import uuid4

    with browser(create_app(settings)) as lead:
        register(lead, "lead")
        path, _, _ = materialize(lead)
        project = path.rsplit("/", 1)[-1]
        baseline = snapshot(lead, path)
        db = Database(settings.database_path)
        with db.transaction(write=True) as repo:
            publish = sync_publish.publish
            at = sync_publish.stamp()
            for _ in range(sync_publish.RETAINED_EVENTS):
                publish(
                    repo.connection,
                    project,
                    "team",
                    "project_changed",
                    None,
                    None,
                    None,
                    str(uuid4()),
                    at,
                )
        first = feed(lead, path, baseline["cursor"], limit=1)
        assert len(first["events"]) == 1 and first["has_more"]
        with db.transaction(write=True) as repo:
            publish(
                repo.connection,
                project,
                "team",
                "project_changed",
                None,
                None,
                None,
                str(uuid4()),
                at,
            )
        assert feed(lead, path, baseline["cursor"])["reason"] == "cursor_expired"
        assert not feed(lead, path, first["cursor"])["resync_required"]
        after = snapshot(lead, path)

        def unexpected(*args):
            raise AssertionError("Polling must not rebuild the work projection")

        monkeypatch.setattr(sync_feed, "project_work_state", unexpected)
        assert feed(lead, path, after["cursor"])["events"] == []
        assert require(lead.get(path + "/decisions"), 200)
