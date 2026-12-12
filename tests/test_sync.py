"""Transactional synchronization, focus, inbox isolation and v14 migration."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier, Event
from uuid import uuid4

import pytest
from conftest import drop_sync_schema
from test_auth import COOKIE, browser, register
from test_execution import add, decision, materialize, resolve, route
from test_lobby import joined, save_skills
from test_memberships import accept, invite
from test_planning import create_app
from test_results import log, move, revision, verdict
from test_verification import require

from backend.database import store
from backend.database.store import Database
from backend.services import sync_feed, sync_publish
from backend.services.work_progress import critical_progress

INBOX = "/api/v1/notifications"


def snapshot(client, project):
    return require(client.get(project + "/snapshot"), 200)


def feed(client, project, cursor=None, **extra):
    return require(
        client.get(project + "/events", params=extra | ({"after": cursor} if cursor else {})), 200
    )


def focus(client, path, task_id, version, key="focus"):
    return client.put(
        path + "/work-focus",
        headers={"Idempotency-Key": key},
        json={"task_id": task_id, "expected_version": version},
    )


def watch(client, path, **params):
    return require(client.get(INBOX, params={"project_id": path.split("/")[-1]} | params), 200)


def cards(state):
    return {row["id"]: row for row in state["work"]["kanban"]["cards"]}


def person_for(state, membership):
    return next(
        row for row in state["work"]["world"]["participants"] if row["membership_id"] == membership
    )


def test_empty_snapshot_strict_cursor_and_reconnection(settings, monkeypatch):
    app = create_app(settings)
    with browser(app) as lead:
        register(lead, "lead")
        project, other = [
            "/api/v1/projects/"
            + require(lead.post("/api/v1/projects", json={"name": name}), 201)["id"]
            for name in ("First", "Second")
        ]
        first = snapshot(lead, project)
        assert not first["work"]["kanban"]["cards"]
        assert first["work"] == require(lead.get(project + "/work-state"), 200)
        assert feed(lead, project)["reason"] == "snapshot_required"
        assert feed(lead, project, first["cursor"]) == {
            "events": [],
            "cursor": first["cursor"],
            "has_more": False,
            "reason": None,
            "resync_required": False,
        }
        assert feed(lead, other, first["cursor"])["reason"] == "cursor_invalid"
        assert feed(lead, project, first["cursor"] + "a")["reason"] == "cursor_invalid"
        monkeypatch.setattr(sync_publish, "RETAINED_EVENTS", 2)
        monkeypatch.setattr(sync_feed, "RETAINED_EVENTS", 2)
        for version in range(3):
            lead.put(
                "/api/v1/users/me/avatar",
                json={
                    "expected_version": version,
                    "data": {"body": f"shape{version}"},
                },
            ).raise_for_status()
        assert feed(lead, project, first["cursor"])["reason"] == "cursor_expired"
        refreshed = snapshot(lead, project)
        assert refreshed["work"]["world"]["participants"][0]["avatar"]["body"] == "shape2"
        assert feed(lead, project, refreshed["cursor"])["events"] == []


def test_pagination_replay_restart_and_snapshot_boundary(settings, monkeypatch):
    app = create_app(settings)
    monkeypatch.setattr(sync_publish, "stamp", lambda: "2026-12-10T12:00:00+00:00")
    with browser(app) as lead:
        register(lead, "lead")
        path, _, (root, child) = materialize(lead)
        start = snapshot(lead, path)
        url = route(path, root)
        moved = require(decision(lead, url, "start", 1, key="lost-answer"), 200)
        assert decision(lead, url, "start", 1, key="lost-answer").json() == moved
        first = require(add(lead, url, 2, "one"), 200)["execution"]["blockers"][0]["id"]
        require(add(lead, url, 3, "two"), 200)
        require(resolve(lead, url, first, 4), 200)
        page = feed(lead, path, start["cursor"], limit=1)
        assert page["has_more"]
        assert feed(lead, path, start["cursor"], limit=1) == page
        cookie = lead.cookies[COOKIE]
    with browser(create_app(settings), cookies={COOKIE: cookie}) as reopened:
        current = snapshot(reopened, path)
        events = []
        while True:
            events.extend(page["events"])
            if not page["has_more"]:
                break
            page = feed(reopened, path, page["cursor"], limit=1)
        assert page["cursor"] == current["cursor"]
        assert len({row["id"] for row in events}) == len(events)
        assert len({row["occurred_at"] for row in events}) == 1
        kinds = [row["kind"] for row in events]
        assert kinds.count("plan_task_started") == 1
        assert kinds.count("plan_task_blocker_added") == 2
        assert kinds.count("plan_task_blocker_resolved") == 1
        assert cards(current)[root["id"]]["status"] == "blocked"
        assert cards(current)[child["id"]]["version"] == 1
        assert feed(reopened, path, current["cursor"])["events"] == []


def test_concurrent_snapshot_reads_event_after_old_cursor_and_rollback(settings, monkeypatch):
    app = create_app(settings)
    with browser(app) as lead:
        register(lead, "lead")
        path, _, (root, _) = materialize(lead)
        with closing(Database(settings.database_path).connect()) as conn:
            assert conn.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        paused, proceed = Event(), Event()
        original = sync_feed.project_work_state

        def pause(*args):
            result = original(*args)
            paused.set()
            assert proceed.wait(10)
            return result

        url = route(path, root)
        with browser(app, cookies={COOKIE: lead.cookies[COOKIE]}) as reader:
            with ThreadPoolExecutor(max_workers=1) as pool, monkeypatch.context() as patch:
                patch.setattr(sync_feed, "project_work_state", pause)
                pending = pool.submit(snapshot, reader, path)
                try:
                    assert paused.wait(10)
                    decision(lead, url, "start", 1).raise_for_status()
                finally:
                    proceed.set()
                before = pending.result(10)
            assert cards(before)[root["id"]]["status"] == "todo"
            assert any(
                row["kind"] == "plan_task_started"
                for row in feed(reader, path, before["cursor"])["events"]
            )
        now = snapshot(lead, path)

        def fail(*args, **kwargs):
            raise sqlite3.OperationalError("simulated journal failure")

        with monkeypatch.context() as patch:
            patch.setattr(sync_publish, "publish", fail)
            assert add(lead, url, 2, "rolled back", key="replay").status_code == 503
        assert cards(snapshot(lead, path))[root["id"]]["status"] == "in_progress"
        assert feed(lead, path, now["cursor"])["events"] == []
        assert add(lead, url, 2, "rolled back", key="replay").status_code == 200


def test_focus_cas_private_settings_and_rejoin_epoch(settings):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as member, browser(app) as outsider:
        for actor, name in ((lead, "lead"), (member, "member"), (outsider, "other")):
            register(actor, name)

        def edit(path, _, __, plan):
            worker = next(
                person["id"]
                for person in lead.get(path + "/members").json()
                if person["role"] == "member"
            )
            for task in plan["tasks"]:
                task["additional_assignee_membership_ids"] = [worker]
                task["depends_on"] = []
            plan["tasks"][1]["phase"] = "testing"

        path, _, (first, second) = materialize(lead, member=member, change=edit)
        invite_token = invite(lead, path)
        accept(outsider, invite_token).raise_for_status()
        assert outsider.get(path + "/snapshot").status_code == 404
        assert snapshot(lead, path)["lobby"]["pending_participants"] == 1
        before = snapshot(member, path)
        assert before["lobby"]["pending_participants"] is None
        member_id = before["access"]["membership_id"]
        assert person_for(before, member_id)["next_task"]["task_id"] == first["id"]
        for task in (first, second):
            decision(lead, route(path, task), "start", 1, key=task["id"]).raise_for_status()
        working = snapshot(lead, path)
        cursor = snapshot(member, path)["cursor"]
        lead.put(
            INBOX + "/settings",
            json={
                "disabled_types": ["task_started"],
                "expected_version": 0,
                "frequency": "individual",
            },
        ).raise_for_status()
        assert feed(member, path, cursor)["cursor"] == cursor
        assert feed(member, path, cursor)["events"] == []
        cookie = member.cookies[COOKIE]
        barrier = Barrier(2)

        def select(task):
            with browser(app, cookies={COOKIE: cookie}) as other:
                barrier.wait(timeout=5)
                return focus(other, path, task["id"], 0, task["id"])

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(select, [first, second]))
        assert sorted(row.status_code for row in outcomes) == [200, 409]
        chosen = next(row.json() for row in outcomes if row.status_code == 200)
        assert focus(member, path, chosen["task_id"], 0, chosen["task_id"]).json() == chosen
        published = snapshot(lead, path)
        assert person_for(published, member_id)["published_focus"] == chosen
        assert published["work"]["progress"] == working["work"]["progress"]
        kinds = [row["kind"] for row in feed(lead, path, working["cursor"], limit=100)["events"]]
        assert kinds.count("work_focus_changed") == 1 and "plan_task_complete" not in kinds
        assert focus(member, path, str(uuid4()), 1, "foreign").status_code == 404
        member_cursor = snapshot(member, path)["cursor"]
        member.post(path + "/leave").raise_for_status()
        assert member.get(path + "/events", params={"after": member_cursor}).status_code == 404
        joined(lead, member, path)
        assert feed(member, path, member_cursor)["reason"] == "scope_changed"
        recovered = snapshot(member, path)
        assert person_for(recovered, member_id)["published_focus"]["task_id"] is None
        assert focus(member, path, chosen["task_id"], 2, "lost-assignment").status_code == 404


def test_inbox_reviewer_dedup_bulk_boundary_and_acl(settings):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as member, browser(app) as mentor:
        for actor, name in ((lead, "lead"), (member, "member"), (mentor, "mentor")):
            register(actor, name)

        def edit(path, _, __, plan):
            roster = {row["role"]: row["id"] for row in lead.get(path + "/members").json()}
            plan["tasks"][0].update(
                confirmation_policy="reviewer", reviewer_membership_id=roster["mentor"]
            )
            plan["tasks"][1]["assignee_membership_id"] = roster["member"]

        path, _, (root, child) = materialize(lead, member=member, mentor=mentor, change=edit)
        before = snapshot(mentor, path)
        assert before["technical"] is None and before["work"]["progress"] is None
        assert mentor.get(path + "/decisions").status_code == 403
        assert any(row["kind"] == "task_assigned" for row in watch(member, path)["items"])
        assert watch(mentor, path)["items"] == []
        url = route(path, root)
        move(lead, url, "start", 1).raise_for_status()
        criterion = root["criteria"][0]["id"]
        result, _ = revision(lead, path, url, 2, criterion)
        material = require(log(lead, result, 3, criterion), 201)["id"]
        selected = focus(lead, path, root["id"], 0)
        selected.raise_for_status()
        done = move(lead, url, "submit_for_review", 4, result)
        done.raise_for_status()
        state = snapshot(lead, path)
        assert (
            person_for(state, state["access"]["membership_id"])["published_focus"]["task_id"]
            is None
        )
        submitted = watch(mentor, path, unread_only=True)
        assert watch(member, path)["unread_count"] > 0
        notice = next(row for row in submitted["items"] if row["kind"] == "review_requested")
        assert notice["task_id"] == root["id"]
        assert member.post(INBOX + f"/{notice['id']}/read").status_code == 404
        event_kinds = feed(mentor, path, before["cursor"], limit=100)["events"]
        assert any(row["kind"] == "plan_task_submit_for_review" for row in event_kinds)
        assert all(not row["object_id"] or row["object_id"] != child["id"] for row in event_kinds)
        assert require(mentor.post(INBOX + f"/{notice['id']}/read"), 200)["marked_count"] == 1
        assert require(mentor.post(INBOX + f"/{notice['id']}/read"), 200)["marked_count"] == 0
        with browser(app, cookies={COOKIE: mentor.cookies[COOKIE]}) as other_session:
            assert watch(other_session, path, unread_only=True)["items"] == []
        assert cards(snapshot(lead, path))[root["id"]]["status"] == "review"
        boundary = watch(lead, path)["read_through"]
        verdict(mentor, result, 5, criterion, evidence=[material]).raise_for_status()
        move(mentor, url, "complete", 6, result).raise_for_status()
        assert (
            lead.post(INBOX + "/read-through", json={"read_through": boundary}).status_code == 200
        )
        assert any(
            row["kind"] == "task_completed" for row in watch(lead, path, unread_only=True)["items"]
        )
        assert (
            member.post(INBOX + "/read-through", json={"read_through": boundary}).status_code == 409
        )


def test_migration_rollback_and_seed_do_not_publish_history(settings, monkeypatch):
    db = Database(settings.database_path)
    app = create_app(settings)
    with browser(app) as lead:
        register(lead, "lead")
        path, _, _ = materialize(lead)
        cookie = lead.cookies[COOKIE]
    with db.transaction(write=True) as repo:
        drop_sync_schema(repo.connection)
        repo.connection.execute("PRAGMA user_version=13")
        count = repo.connection.execute("SELECT count(*) FROM membership_events").fetchone()[0]
    with monkeypatch.context() as patch:
        patch.setattr(store, "MARKERS", (*store.MARKERS, "INVALID DDL"))
        with pytest.raises(sqlite3.OperationalError):
            db.initialize()
    with db.transaction() as repo:
        assert repo.connection.execute("PRAGMA user_version").fetchone() == (13,)
        assert not repo.connection.execute(
            "SELECT 1 FROM sqlite_master WHERE name='sync_events'"
        ).fetchone()
    db.initialize()
    db.initialize()
    with db.transaction() as repo:
        assert repo.connection.execute("PRAGMA user_version").fetchone() == (29,)
        assert repo.connection.execute("PRAGMA foreign_key_check").fetchall() == []
        assert (
            repo.connection.execute("SELECT count(*) FROM membership_events").fetchone()[0] == count
        )
        assert repo.connection.execute("SELECT count(*) FROM sync_events").fetchone()[0] == 0
        assert repo.connection.execute("SELECT count(*) FROM notifications").fetchone()[0] == 0
    with browser(create_app(settings), cookies={COOKIE: cookie}) as lead:
        state = snapshot(lead, path)
        assert state["work"]["basis"]["plan_id"]
        assert state["notifications_unread"] == 0
        assert require(lead.get(path + "/decisions"), 200)
        assert feed(lead, path, state["cursor"])["events"] == []


def test_critical_results_remain_distinct_from_joint_point():
    def task(identifier, required, current):
        return {
            "id": identifier,
            "required": required,
            "priority": "critical",
            "milestone_id": "point",
            "integration": True,
            "result": {"confirmation_current": current},
        }

    rows = [task("a", True, True), task("b", True, False), task("extra", False, False)]
    point = {"id": "point", "state": "confirmed", "integration_scope": "final"}
    metric = critical_progress({"id": "plan"}, rows, [point])
    assert metric["required_task_ids"] == ["a", "b"]
    assert (metric["numerator"], metric["denominator"]) == (0, 3)
    rows[1]["result"]["confirmation_current"] = True
    assert critical_progress({"id": "plan"}, rows, [point])["numerator"] == 3
    point["state"] = "needs_review"
    assert critical_progress({"id": "plan"}, rows, [point])["numerator"] == 0


def test_avatar_fanout_and_skill_invalidation_have_safe_metadata(settings):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as member:
        register(lead, "lead")
        register(member, "member")
        path, _, _ = materialize(lead, member=member)
        other = (
            "/api/v1/projects/"
            + require(member.post("/api/v1/projects", json={"name": "Other"}), 201)["id"]
        )
        left, right = snapshot(lead, path), snapshot(member, other)
        member.put(
            "/api/v1/users/me/avatar",
            json={
                "expected_version": 0,
                "data": {"body": "portable"},
            },
        ).raise_for_status()
        save_skills(member, path, 1, private_constraints="unique hidden text").raise_for_status()
        team_feed = feed(lead, path, left["cursor"])
        other_feed = feed(member, other, right["cursor"])
        assert [row["kind"] for row in team_feed["events"]] == ["avatar_changed", "skills_changed"]
        assert [row["kind"] for row in other_feed["events"]] == ["avatar_changed"]
        assert other not in str(team_feed) and "unique hidden text" not in str(team_feed)
        assert "unique hidden text" not in str(snapshot(lead, path))


def test_grouped_notice_remains_unread_when_newer_source_crosses_boundary(settings):
    with browser(create_app(settings)) as lead:
        register(lead, "lead")

        def edit(_, __, ___, plan):
            plan["tasks"][1]["depends_on"] = []

        path, _, (first, second) = materialize(lead, change=edit)
        decision(lead, route(path, first), "start", 1, key="first").raise_for_status()
        inbox = watch(lead, path, unread_only=True)
        started = next(item for item in inbox["items"] if item["kind"] == "task_started")
        decision(lead, route(path, second), "start", 1, key="second").raise_for_status()
        require(
            lead.post(INBOX + "/read-through", json={"read_through": inbox["read_through"]}), 200
        )
        grouped = next(
            item
            for item in watch(lead, path, unread_only=True)["items"]
            if item["kind"] == "task_started"
        )
        assert grouped["id"] == started["id"]
        assert grouped["event_count"] == 2 and grouped["event_id"] != started["event_id"]
        page = watch(lead, path, limit=1)
        if page["next_after"]:
            following = watch(lead, path, limit=1, after=page["next_after"])
            assert page["items"][0]["id"] != following["items"][0]["id"]
