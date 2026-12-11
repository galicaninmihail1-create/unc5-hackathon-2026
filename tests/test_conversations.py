"""Offline v15 conversations through the real HTTP and synchronization paths."""

import base64
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime
from threading import Barrier, Event
from uuid import uuid4

import pytest
from conftest import drop_chat_schema
from test_auth import COOKIE, browser, register
from test_cases import upload
from test_execution import materialize
from test_lobby import joined
from test_memberships import create
from test_planning import create_app as create_planning_app
from test_sync import feed, snapshot, watch

from backend.database import store
from backend.database.store import Database
from backend.main import create_app
from backend.services import conversations, sync_publish
from backend.services.memberships import MembershipService


def require(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


def spaces(client, path):
    return {entry["kind"]: entry["id"] for entry in require(client.get(path + "/threads"))}


def messages(path, thread):
    return f"{path}/threads/{thread}/messages"


def send(client, url, key, body="Synthetic message", **extra):
    return client.post(url, headers={"Idempotency-Key": key}, json={"body": body, **extra})


def get_history(client, url, **params):
    return require(client.get(url, params=params))


def test_team_personal_persistence_and_no_ai_job(settings):
    app = create_app(replace(settings, ai_disabled=True))
    with browser(app) as lead, browser(app) as member, browser(app) as mentor:
        register(lead, "lead")
        register(member, "member")
        register(mentor, "mentor")
        path = create(lead)
        membership = joined(lead, member, path)
        joined(lead, mentor, path, "mentor")
        first, second = spaces(lead, path), spaces(member, path)
        assert first["team"] == second["team"] and first["private"] != second["private"]
        team = messages(path, first["team"])
        private = messages(path, second["private"])
        assert get_history(member, private)["messages"] == []
        assert require(send(member, team, "team"), 201)["author_id"] == membership["id"]
        payload = require(send(member, private, "personal"), 201)
        assert payload["author_id"] == membership["id"] and payload["author_kind"] == "participant"
        assert lead.get(private).status_code == 404
        assert send(lead, private, "spoof").status_code == 404
        assert (
            send(
                lead, messages(path, first["private"]), "known-id", reply_to=payload["id"]
            ).status_code
            == 404
        )
        assert mentor.get(private).status_code == 403
        assert mentor.get(team).status_code == 403
        assert mentor.get(path + "/threads").status_code == 403
        assert [post["body"] for post in get_history(lead, team)["messages"]] == [
            "Synthetic message"
        ]
        assert member.get(path + "/jobs").json() == []
        token = member.cookies[COOKIE]
    with browser(create_app(settings), cookies={COOKIE: token}) as restarted:
        assert spaces(restarted, path) == second
        assert get_history(restarted, private)["messages"] == [payload]
    with Database(settings.database_path).transaction() as repo:
        assert repo.connection.execute("SELECT COUNT(*) FROM chat_threads").fetchone() == (2,)
        assert repo.connection.execute("PRAGMA quick_check").fetchone() == ("ok",)
        assert repo.connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_private_sync_changes_only_own_channel_and_team_events_have_no_content(settings):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as member:
        register(lead, "lead")
        register(member, "member")
        path = create(lead)
        joined(lead, member, path)
        ids = spaces(member, path)
        before_lead = snapshot(lead, path)
        before_member = snapshot(member, path)
        old_inbox = watch(lead, path)
        work = require(lead.get(path + "/work-state"))
        private = messages(path, ids["private"])
        body = "SYNTHETIC PRIVATE MARKER"
        created = require(send(member, private, "private", body), 201)
        events = feed(member, path, before_member["cursor"])
        assert len(events["events"]) == 1
        event = events["events"][0]
        assert event["kind"] == "chat_changed" and event["visibility"] == "personal"
        assert event["areas"] == ["chat"]
        for field in ("object_id", "actor_id", "object_version"):
            assert event[field] is None
        assert body not in json.dumps(events) and created["id"] not in json.dumps(events)
        assert feed(lead, path, before_lead["cursor"])["events"] == []
        assert snapshot(lead, path)["cursor"] == before_lead["cursor"]
        assert require(lead.get(path + "/work-state")) == work
        assert watch(lead, path) == old_inbox
        assert (
            snapshot(member, path)["notifications_unread"] == before_member["notifications_unread"]
        )
        assert require(send(member, private, "private", body), 201) == created
        assert feed(member, path, events["cursor"])["events"] == []

        require(send(member, messages(path, ids["team"]), "team", "Team marker"), 201)
        team_events = feed(lead, path, before_lead["cursor"])["events"]
        assert len(team_events) == 1 and team_events[0]["visibility"] == "team"
        assert team_events[0]["kind"] == "chat_changed"
        assert "Team marker" not in json.dumps(team_events)


def test_late_join_rejoin_and_transfer_cutoffs(settings):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as member, browser(app) as newcomer:
        register(lead, "lead")
        register(member, "member")
        register(newcomer, "newcomer")
        path = create(lead)
        joined(lead, member, path)
        first = spaces(lead, path)
        team = messages(path, first["team"])
        old = require(send(lead, team, "old"), 201)
        joined(lead, newcomer, path)
        assert get_history(newcomer, team)["messages"] == []
        require(send(lead, team, "reply", reply_to=old["id"]), 201)
        assert get_history(newcomer, team)["messages"][0]["reply_to"] is None
        assert send(newcomer, team, "old-parent", reply_to=old["id"]).status_code == 404

        private = messages(path, spaces(member, path)["private"])
        require(send(member, private, "one"), 201)
        require(send(member, private, "two"), 201)
        cursor = get_history(member, private, limit=1)["next_cursor"]
        event_cursor = snapshot(member, path)["cursor"]
        assert member.post(path + "/leave").status_code == 204
        assert member.get(private, params={"cursor": cursor}).status_code == 404
        assert send(member, private, "one").status_code == 404
        require(send(lead, team, "while-away"), 201)
        membership = joined(lead, member, path)
        assert messages(path, spaces(member, path)["private"]) == private
        assert get_history(member, private)["messages"] == []
        assert get_history(member, team)["messages"] == []
        assert member.get(private, params={"cursor": cursor}).status_code == 409
        assert feed(member, path, event_cursor)["resync_required"]
        assert send(member, private, "one").status_code == 409
        require(send(member, private, "three"), 201)
        require(send(member, private, "four"), 201)
        latest = get_history(member, private, limit=1)["next_cursor"]

        require(lead.post(path + "/transfer-ownership", json={"member_id": membership["id"]}))
        assert member.get(private, params={"cursor": latest}).status_code == 409
        assert len(get_history(member, private)["messages"]) == 2
        assert lead.get(private).status_code == 404


def test_private_task_context_checks_current_plan_and_scope(settings):
    app = create_planning_app(settings)
    with browser(app) as lead:
        register(lead, "lead")
        path, approved, (root, child) = materialize(lead)
        other, _, (foreign, _) = materialize(lead)
        ids = spaces(lead, path)
        private, team = messages(path, ids["private"]), messages(path, ids["team"])
        a = require(send(lead, private, "root", task_id=root["id"]), 201)
        b = require(send(lead, private, "child", task_id=child["id"]), 201)
        assert a["thread_id"] == b["thread_id"] == ids["private"]
        assert [m["id"] for m in get_history(lead, private, task_id=root["id"])["messages"]] == [
            a["id"]
        ]
        assert len(get_history(lead, private)["messages"]) == 2
        assert send(lead, private, "foreign", task_id=foreign["id"]).status_code == 404
        assert lead.get(private, params={"task_id": foreign["id"]}).status_code == 404
        assert send(lead, team, "team", task_id=root["id"]).status_code == 422
        assert lead.get(messages(other, ids["private"])).status_code == 404
        with Database(settings.database_path).transaction(write=True) as repo:
            repo.connection.execute(
                "UPDATE plan_versions SET state='draft', draft_id=NULL WHERE id=?",
                (approved["id"],),
            )
        assert all(m["task_id"] is None for m in get_history(lead, private)["messages"])
        assert lead.get(private, params={"task_id": root["id"]}).status_code == 404
        assert send(lead, private, "root", task_id=root["id"]).status_code == 404


def test_signed_pagination_scope_order_and_opaque_boundary(settings):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as member:
        register(lead, "lead")
        register(member, "member")
        path, other = create(lead), create(lead, "Other")
        joined(lead, member, path)
        team = messages(path, spaces(lead, path)["team"])
        created = [require(send(lead, team, str(i), str(i)), 201)["id"] for i in range(5)]
        page = get_history(lead, team, limit=2)
        cursor = page["next_cursor"]
        payload = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))[32:]
        assert all(value.encode() not in payload for value in (created[-1], team.split("/")[-2]))
        assert lead.get(team, params={"cursor": "A" + cursor}).status_code == 409
        assert member.get(team, params={"cursor": cursor}).status_code == 409
        assert (
            lead.get(
                messages(other, spaces(lead, other)["team"]), params={"cursor": cursor}
            ).status_code
            == 409
        )
        assert (
            lead.get(
                messages(path, spaces(lead, path)["private"]), params={"cursor": cursor}
            ).status_code
            == 409
        )
        require(send(lead, team, "late", "New concurrent tail"), 201)
        seen = [item["id"] for item in page["messages"]]
        while cursor:
            page = get_history(lead, team, limit=2, cursor=cursor)
            seen.extend(item["id"] for item in page["messages"])
            cursor = page["next_cursor"]
        assert seen == created[::-1]


def test_atomic_unique_append_with_concurrent_devices_and_equal_times(settings, monkeypatch):
    class FixedClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 11, tzinfo=UTC)

    monkeypatch.setattr(conversations, "datetime", FixedClock)
    app = create_app(settings)
    with browser(app) as lead:
        register(lead, "lead")
        path = create(lead)
        team = messages(path, spaces(lead, path)["team"])
        barrier = Barrier(4)
        token = lead.cookies[COOKIE]

        def contend(key):
            with browser(app, cookies={COOKIE: token}) as device:
                barrier.wait(timeout=10)
                return require(send(device, team, key, key), 201)

        with ThreadPoolExecutor(max_workers=4) as pool:
            same, replay, other, last = pool.map(contend, ("same", "same", "other", "last"))
        assert same == replay
        assert same["created_at"] == other["created_at"] == last["created_at"]
        assert send(lead, team, "same", "conflict").status_code == 409
        with Database(settings.database_path).transaction() as repo:
            assert repo.connection.execute("SELECT COUNT(*) FROM chat_threads").fetchone() == (1,)
            stored = repo.connection.execute(
                "SELECT id,sequence FROM chat_messages ORDER BY sequence DESC"
            ).fetchall()
        assert [sequence for _, sequence in stored] == [3, 2, 1]
        assert [message["id"] for message in get_history(lead, team)["messages"]] == [
            id_ for id_, _ in stored
        ]


def test_author_input_csrf_session_and_scoped_write_rate(settings, monkeypatch):
    monkeypatch.setattr(conversations, "RATE_LIMIT", 1)
    app = create_app(settings)
    with browser(app) as lead, browser(app) as unknown:
        register(lead, "lead")
        path = create(lead)
        ids = spaces(lead, path)
        team, private = messages(path, ids["team"]), messages(path, ids["private"])
        assert unknown.get(team).status_code == 401
        assert unknown.post(team, json={"body": "A"}).status_code == 401
        assert (
            lead.post(team, headers={"X-Hakai-CSRF": "0"}, json={"body": "Message"}).status_code
            == 403
        )
        assert (
            lead.post(
                team, headers={"Origin": "https://other.invalid"}, json={"body": "Message"}
            ).status_code
            == 403
        )
        for fields in ({"author_id": str(uuid4())}, {"author_kind": "hako"}, {"role": "teamlead"}):
            assert send(lead, team, "forge", **fields).status_code == 422
        assert send(lead, team, "oversize", "a" * 4001).status_code == 422
        assert send(lead, team, "empty", "   ").status_code == 422
        result = require(send(lead, private, "private"), 201)
        throttled = send(lead, private, "extra")
        assert throttled.status_code == 429
        assert throttled.headers["Retry-After"] == str(conversations.RATE_WINDOW)
        assert require(send(lead, private, "private"), 201) == result
        assert send(lead, team, "team").status_code == 201


def test_event_failure_rolls_back_message_thread_and_sequence(settings, monkeypatch):
    app = create_app(settings)
    with browser(app) as lead:
        register(lead, "lead")
        path = create(lead)
        url = messages(path, spaces(lead, path)["private"])
        cursor = snapshot(lead, path)["cursor"]
        original = sync_publish.publish

        def fail(*args):
            original(*args)
            raise RuntimeError("Injected event failure")

        with monkeypatch.context() as patch:
            patch.setattr(sync_publish, "publish", fail)
            with pytest.raises(RuntimeError, match="Injected event failure"):
                send(lead, url, "retry")
        assert get_history(lead, url)["messages"] == []
        assert feed(lead, path, cursor)["events"] == []
        require(send(lead, url, "retry"), 201)
        assert len(feed(lead, path, cursor)["events"]) == 1
        with Database(settings.database_path).transaction() as repo:
            assert repo.connection.execute("SELECT last_sequence FROM chat_threads").fetchone() == (
                1,
            )


def test_concurrent_departure_and_append_are_serialized(settings, monkeypatch):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as member:
        register(lead, "lead")
        register(member, "member")
        path = create(lead)
        membership = joined(lead, member, path)
        url = messages(path, spaces(member, path)["team"])
        entered, release, departing = Event(), Event(), Event()
        append = conversations.append
        end = MembershipService.end

        def held(*args, **kwargs):
            entered.set()
            assert release.wait(10)
            return append(*args, **kwargs)

        def observed(*args, **kwargs):
            departing.set()
            return end(*args, **kwargs)

        monkeypatch.setattr(conversations, "append", held)
        monkeypatch.setattr(MembershipService, "end", observed)
        with ThreadPoolExecutor(max_workers=2) as pool:
            writing = pool.submit(send, member, url, "concurrent")
            try:
                assert entered.wait(10)
                leaving = pool.submit(member.post, path + "/leave")
                assert departing.wait(10)
            finally:
                release.set()
            assert require(writing.result(timeout=12), 201)["author_id"] == membership["id"]
            assert leaving.result(timeout=12).status_code == 204
        assert member.get(url).status_code == 404
        assert send(member, url, "concurrent").status_code == 404
        assert get_history(lead, url)["messages"][0]["author_id"] == membership["id"]


def test_additive_migration_rollback_preserves_v14_rows_blob_and_history(settings, monkeypatch):
    app = create_app(settings)
    with browser(app) as lead:
        register(lead, "lead")
        path = create(lead)
        original = b"synthetic organiser text"
        require(upload(lead, path, "case.txt", original), 201)
        token = lead.cookies[COOKIE]
    db = Database(settings.database_path)
    with db.transaction(write=True) as repo:
        conn = repo.connection
        drop_chat_schema(conn)
        conn.execute("PRAGMA user_version=14")
        saved = conn.execute("SELECT id,author_id,original FROM case_versions").fetchone()
        assert saved[2] == original
        event_count = conn.execute("SELECT COUNT(*) FROM sync_events").fetchone()
    with monkeypatch.context() as patch:
        patch.setattr(store, "CHAT_SCHEMA", (*store.CHAT_SCHEMA, "INVALID DDL"))
        with pytest.raises(sqlite3.OperationalError):
            db.initialize()
    with db.transaction() as repo:
        assert repo.connection.execute("PRAGMA user_version").fetchone() == (14,)
        assert not repo.connection.execute(
            "SELECT name FROM sqlite_master WHERE name LIKE 'chat_%'"
        ).fetchall()
    db.initialize()
    db.initialize()
    with db.transaction() as repo:
        conn = repo.connection
        assert conn.execute("PRAGMA user_version").fetchone() == (25,)
        assert conn.execute("SELECT id,author_id,original FROM case_versions").fetchone() == saved
        assert conn.execute("SELECT COUNT(*) FROM sync_events").fetchone() == event_count
        assert conn.execute("SELECT COUNT(*) FROM chat_messages").fetchone() == (0,)
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("PRAGMA quick_check").fetchone() == ("ok",)
    with db.transaction(write=True) as repo, pytest.raises(sqlite3.IntegrityError):
        repo.connection.execute(
            "INSERT INTO chat_threads (id,project_id,kind,owner_id) VALUES (?,?,?,?)",
            (str(uuid4()), path.rsplit("/", 1)[-1], "private", str(uuid4())),
        )
    with browser(create_app(settings), cookies={COOKIE: token}) as lead:
        team = messages(path, spaces(lead, path)["team"])
        assert get_history(lead, team)["messages"] == []
        require(send(lead, team, "after-upgrade"), 201)
        assert lead.delete(path).status_code == 204
