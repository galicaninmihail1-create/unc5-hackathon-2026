from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from test_auth import browser, register
from test_conversations import messages, send, spaces
from test_execution import add, decision, materialize, route
from test_lobby import joined
from test_planning import create_app
from test_sync import feed, snapshot
from test_verification import require

from backend.services import discussion_excerpts, discussion_results, discussions
from backend.services.errors import DomainError

NOW = 1800000000


def work_issue(lead, first):
    path, _, (task, _) = materialize(lead, member=first)
    url = route(path, task)
    require(decision(lead, url, "start", 1), 200)
    card = require(add(lead, url, 2, "Need a compatible contract"), 200)
    return path, url, card["execution"]["blockers"][0]["id"]


def vote(conn, project, actor, proposal, key, *, choice="accept", now=NOW):
    return discussions.decide(
        conn,
        project,
        actor,
        proposal,
        key,
        decision=choice,
        expected_version=1,
        expected_decision_version=0,
        now=now,
    )


def roster(conn, group):
    return conn.execute("SELECT roster_version FROM discussions WHERE id=?", (group,)).fetchone()[0]


def period(conn, group, member):
    return conn.execute(
        """SELECT id FROM discussion_periods WHERE discussion_id=? AND member_id=?
           AND ended_reason IS NULL""",
        (group, member),
    ).fetchone()[0]


def test_atomic_activation_late_admission_archive_and_reopen(settings):
    app = create_app(settings)
    db = app.state.auth.database
    with (
        browser(app) as lead,
        browser(app) as first,
        browser(app) as second,
        browser(app) as viewer,
    ):
        lead_id = register(lead, "lead").json()["id"]
        first_id = register(first, "first").json()["id"]
        second_id = register(second, "second").json()["id"]
        viewer_id = register(viewer, "viewer").json()["id"]
        path, task_url, issue = work_issue(lead, first)
        second_member = joined(lead, second, path)["id"]
        viewer_member = joined(lead, viewer, path)["id"]
        project = path.rsplit("/", 1)[-1]
        viewer_cursor = snapshot(viewer, path)["cursor"]
        members = require(lead.get(path + "/members"), 200)
        first_member = next(m["id"] for m in members if m["user_id"] == first_id)

        with db.transaction(write=True) as repo:
            invitation = discussions.propose(
                repo.connection,
                project,
                first_id,
                issue,
                {second_member},
                "create",
                now=NOW,
            )
            assert (
                vote(repo.connection, project, lead_id, invitation, "decline", choice="refuse")[
                    "state"
                ]
                == "pending"
            )

        barrier = Barrier(2)

        def agree(actor, key):
            barrier.wait(timeout=5)
            with db.transaction(write=True) as repo:
                return vote(repo.connection, project, actor, invitation, key)

        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(agree, first_id, "first"), pool.submit(agree, second_id, "second")]
            views = [job.result(timeout=10) for job in jobs]
        assert {view["state"] for view in views} == {"pending", "accepted"}
        group = next(view["discussion_id"] for view in views if view["discussion_id"])

        url = messages(path, spaces(first, path)["private"])
        private = require(send(first, url, "private", "Я🧪 confidential context"), 201)

        with db.transaction(write=True) as repo:
            conn = repo.connection
            assert vote(conn, project, first_id, invitation, "first")["discussion_id"] == group
            assert conn.execute("SELECT count(*) FROM discussions").fetchone()[0] == 1
            grant = discussion_excerpts.share(
                conn,
                project,
                first_id,
                group,
                "share",
                source_id=private["id"],
                start=0,
                end=2,
                selected="Я🧪",
                recipients={second_member},
                explicit=True,
                purpose="display",
                expected_roster_version=roster(conn, group),
                now=NOW,
            )
            assert discussion_excerpts.read(conn, project, second_id, group, grant)["body"] == "Я🧪"
            original = discussions.append(
                conn,
                project,
                first_id,
                group,
                "original",
                "Original",
                expected_period=period(conn, group, first_member),
                now=NOW,
            )
            summary_grant = discussion_excerpts.share(
                conn,
                project,
                first_id,
                group,
                "share-summary",
                source_id=private["id"],
                start=0,
                end=2,
                selected="Я🧪",
                recipients={first_member, second_member},
                explicit=True,
                purpose="summary",
                expected_roster_version=roster(conn, group),
                now=NOW,
            )
            summary = discussion_results.publish(
                conn,
                project,
                first_id,
                group,
                "summary",
                body="First result",
                recipients={first_member, second_member},
                sources={("excerpt", summary_grant)},
                expected_roster_version=roster(conn, group),
                now=NOW,
            )
            revision = discussion_results.publish(
                conn,
                project,
                first_id,
                group,
                "revision",
                body="Revised result",
                recipients={first_member, second_member},
                sources={("message", original)},
                expected_roster_version=roster(conn, group),
                now=NOW,
                supersedes=summary,
            )
            assert (
                discussion_results.read(conn, project, second_id, group, revision)["body"]
                == "Revised result"
            )
            with pytest.raises(DomainError, match="найти"):
                discussions.history(conn, project, lead_id, group)
        assert feed(viewer, path, viewer_cursor)["events"] == []

        with db.transaction(write=True) as repo:
            conn = repo.connection
            outdated = discussions.propose_change(
                conn,
                project,
                first_id,
                group,
                "outdated",
                kind="close",
                now=NOW,
                expected_roster_version=roster(conn, group),
            )
            vote(conn, project, first_id, outdated, "outdated-vote")
            new = discussions.propose_change(
                conn,
                project,
                first_id,
                group,
                "invite",
                kind="join",
                target=viewer_member,
                now=NOW,
                expected_roster_version=roster(conn, group),
            )
            vote(conn, project, viewer_id, new, "join")
            with pytest.raises(DomainError, match="найти"):
                discussion_excerpts.read(conn, project, viewer_id, group, grant)
            discussion_excerpts.revoke(
                conn, project, first_id, grant, "revoke", expected_version=1, now=NOW
            )
            with pytest.raises(DomainError, match="найти"):
                discussion_excerpts.read(conn, project, second_id, group, grant)
            assert discussions.history(conn, project, viewer_id, group) == []
            assert (
                discussions.invitation(conn, project, second_id, outdated, NOW)["state"] == "stale"
            )
            with pytest.raises(DomainError, match="найти"):
                discussions.append(
                    conn,
                    project,
                    viewer_id,
                    group,
                    "bad-ref",
                    "No",
                    expected_period=period(conn, group, viewer_member),
                    now=NOW,
                    reply_to=original,
                )
            with pytest.raises(DomainError, match="найти"):
                discussion_results.read(conn, project, viewer_id, group, revision)
            discussion_excerpts.revoke(
                conn,
                project,
                first_id,
                summary_grant,
                "revoke-summary",
                expected_version=1,
                now=NOW,
            )
            with pytest.raises(DomainError, match="найти"):
                discussion_results.read(conn, project, second_id, group, revision)
            close = discussions.propose_change(
                conn,
                project,
                first_id,
                group,
                "closing",
                kind="close",
                now=NOW,
                expected_roster_version=roster(conn, group),
            )
            for actor in (first_id, second_id, viewer_id):
                view = vote(conn, project, actor, close, "close")
            assert view["state"] == "accepted"
            assert discussions.history(conn, project, first_id, group)[0]["id"] == original
            with pytest.raises(DomainError, match="только для чтения"):
                discussions.append(
                    conn,
                    project,
                    first_id,
                    group,
                    "closed",
                    "No",
                    expected_period=period(conn, group, first_member),
                    now=NOW,
                )
            reopening = discussions.propose(
                conn,
                project,
                first_id,
                issue,
                {second_member},
                "reopen",
                reopen=True,
                now=NOW,
                join_self=True,
            )
            assert vote(conn, project, second_id, reopening, "reopen")["discussion_id"] == group
            discussions.append(
                conn,
                project,
                first_id,
                group,
                "new",
                "After reopening",
                expected_period=period(conn, group, first_member),
                now=NOW,
            )
            assert discussions.history(conn, project, viewer_id, group) == []
        assert require(lead.get(task_url), 200)["status"] == "blocked"


def test_exclusion_holds_closure_and_last_voluntary_exit(settings):
    app = create_app(settings)
    db = app.state.auth.database
    with browser(app) as lead, browser(app) as first:
        lead_id = register(lead, "lead").json()["id"]
        first_id = register(first, "first").json()["id"]
        path, _, issue = work_issue(lead, first)
        project = path.rsplit("/", 1)[-1]
        roster_rows = require(lead.get(path + "/members"), 200)
        by_user = {row["user_id"]: row["id"] for row in roster_rows}

        with db.transaction(write=True) as repo:
            conn = repo.connection
            invitation = discussions.propose(
                conn,
                project,
                lead_id,
                issue,
                {by_user[first_id]},
                "create",
                join_self=True,
                now=NOW,
            )
            group = vote(conn, project, first_id, invitation, "agree")["discussion_id"]
            discussions.leave_or_remove(
                conn,
                project,
                lead_id,
                group,
                "remove",
                target=by_user[first_id],
                reason="Reviewed conduct",
                expected_period=period(conn, group, by_user[first_id]),
                now=NOW,
            )
            with pytest.raises(DomainError, match="найти"):
                discussions.history(conn, project, first_id, group)
            with pytest.raises(DomainError, match="модерации"):
                discussions.propose_change(
                    conn,
                    project,
                    lead_id,
                    group,
                    "close",
                    kind="close",
                    now=NOW,
                    expected_roster_version=roster(conn, group),
                )
            own = period(conn, group, by_user[lead_id])
            discussions.leave_or_remove(
                conn, project, lead_id, group, "leave", expected_period=own, now=NOW
            )
            discussions.leave_or_remove(
                conn, project, lead_id, group, "leave", expected_period=own, now=NOW
            )
            assert conn.execute("SELECT state FROM discussions").fetchone()[0] == "restricted"
            assert (
                conn.execute("SELECT reason FROM discussion_moderation").fetchone()[0]
                == "Reviewed conduct"
            )
            duplicate = discussions.propose(
                conn, project, lead_id, issue, {by_user[first_id]}, "bypass", now=NOW
            )
            with pytest.raises(DomainError, match="найти"):
                discussions.invitation(conn, project, lead_id, duplicate, NOW)


def test_v19_migration_rollback_preserves_v18_material_and_events(settings, monkeypatch):
    from sqlite3 import OperationalError

    from test_cases import upload
    from test_memberships import create

    from backend.database import store

    app = create_app(settings)
    db = app.state.auth.database
    with monkeypatch.context() as patch:
        patch.setattr(store, "SCHEMA_VERSION", 18)
        with browser(app) as lead:
            register(lead, "lead")
            path = create(lead)
            require(upload(lead, path, "before.txt", b"existing material"), 201)
    with db.transaction() as repo:
        conn = repo.connection
        old = conn.execute("SELECT id,original FROM case_versions").fetchall()
        before_events = conn.execute("SELECT * FROM sync_events ORDER BY ordinal").fetchall()
        assert old[0][1] == b"existing material"
    with monkeypatch.context() as patch:
        patch.setattr(store, "DISCUSSION_SCHEMA", (*store.DISCUSSION_SCHEMA, "INVALID DDL"))
        with pytest.raises(OperationalError):
            db.initialize()
    with db.transaction() as repo:
        conn = repo.connection
        assert conn.execute("PRAGMA user_version").fetchone() == (18,)
        assert not conn.execute(
            "SELECT name FROM sqlite_schema WHERE name='discussions'"
        ).fetchall()
        assert not conn.execute(
            "SELECT name FROM sqlite_schema WHERE name='chat_mini_questions'"
        ).fetchall()

    db.initialize()
    db.initialize()
    with db.transaction() as repo:
        conn = repo.connection
        assert conn.execute("PRAGMA user_version").fetchone() == (19,)
        assert conn.execute("SELECT id,original FROM case_versions").fetchall() == old
        assert (
            conn.execute("SELECT * FROM sync_events ORDER BY ordinal").fetchall() == before_events
        )
        assert conn.execute("SELECT count(*) FROM discussions").fetchone() == (0,)
        assert conn.execute("PRAGMA quick_check").fetchone() == ("ok",)
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()


def test_expiry_cancel_and_activation_publish_are_transactional(settings, monkeypatch):
    app = create_app(settings)
    db = app.state.auth.database
    with browser(app) as lead, browser(app) as first:
        lead_id = register(lead, "lead").json()["id"]
        first_id = register(first, "first").json()["id"]
        path, _, issue = work_issue(lead, first)
        project = path.rsplit("/", 1)[-1]
        roster_rows = require(lead.get(path + "/members"), 200)
        first_member = next(row["id"] for row in roster_rows if row["user_id"] == first_id)

        with db.transaction(write=True) as repo:
            expired = discussions.propose(
                repo.connection,
                project,
                lead_id,
                issue,
                {first_member},
                "first",
                join_self=True,
                now=NOW,
                ttl=60,
            )
        with (
            pytest.raises(DomainError, match="больше не принимает"),
            db.transaction(write=True) as repo,
        ):
            vote(repo.connection, project, first_id, expired, "expired", now=NOW + 60)

        with db.transaction(write=True) as repo:
            conn = repo.connection
            canceled = discussions.propose(
                conn,
                project,
                lead_id,
                issue,
                {first_member},
                "second",
                now=NOW + 60,
            )
            discussions.cancel_proposal(
                conn, project, lead_id, canceled, "cancel", expected_version=1, now=NOW + 61
            )
            assert (
                discussions.invitation(conn, project, first_id, canceled, NOW + 61)["state"]
                == "canceled"
            )
            invitation = discussions.propose(
                conn,
                project,
                lead_id,
                issue,
                {first_member},
                "third",
                join_self=True,
                now=NOW + 61,
            )
        cursor = snapshot(first, path)["cursor"]
        emit = discussions.sync_publish.publish

        def fail_after_event(*args, **kwargs):
            emit(*args, **kwargs)
            raise RuntimeError("Injected publication failure")

        with monkeypatch.context() as patch:
            patch.setattr(discussions.sync_publish, "publish", fail_after_event)
            with (
                pytest.raises(RuntimeError, match="publication failure"),
                db.transaction(write=True) as repo,
            ):
                vote(repo.connection, project, first_id, invitation, "retry", now=NOW + 62)

        assert feed(first, path, cursor)["events"] == []
        with db.transaction(write=True) as repo:
            group = vote(repo.connection, project, first_id, invitation, "retry", now=NOW + 62)[
                "discussion_id"
            ]
            assert group
            assert repo.connection.execute("SELECT COUNT(*) FROM discussions").fetchone()[0] == 1
        assert first.post(path + "/leave").status_code == 204
        with db.transaction() as repo:
            assert (
                repo.connection.execute(
                    "SELECT ended_reason FROM discussion_periods WHERE member_id=?", (first_member,)
                ).fetchone()[0]
                == "left"
            )
            with pytest.raises(DomainError, match="найти"):
                discussions.history(repo.connection, project, first_id, group)
