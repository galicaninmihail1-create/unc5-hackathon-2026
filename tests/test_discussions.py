from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from test_auth import browser, register
from test_conversations import messages, send, spaces
from test_execution import add, decision, materialize, route
from test_lobby import joined
from test_planning import create_app
from test_sync import INBOX, feed, snapshot, watch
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
        viewer_snapshot = snapshot(viewer, path)
        viewer_snapshot.pop("server_time")
        viewer_cursor = viewer_snapshot["cursor"]
        viewer_inbox = watch(viewer, path)
        unread = require(viewer.get(INBOX + "/unread-count", params={"project_id": project}), 200)
        work = require(viewer.get(path + "/work-state"), 200)
        decisions = require(viewer.get(path + "/decisions"), 200)
        viewer_jobs = require(viewer.get(path + "/jobs"), 200)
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
            conn.execute(
                """INSERT INTO discussion_results
                   (id,project_id,discussion_id,author_id,body,created_at)
                   VALUES ('legacy',?,?,?,'Unproven content',?)""",
                (project, group, first_member, NOW),
            )
            conn.execute(
                "INSERT INTO discussion_result_audience VALUES ('legacy',?)",
                (period(conn, group, second_member),),
            )
            with pytest.raises(DomainError, match="найти"):
                discussion_results.read(conn, project, second_id, group, "legacy")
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
        timeline = feed(viewer, path, viewer_cursor)
        assert timeline["events"] == [] and timeline["cursor"] == viewer_cursor
        assert watch(viewer, path) == viewer_inbox
        assert (
            require(viewer.get(INBOX + "/unread-count", params={"project_id": project}), 200)
            == unread
        )
        assert require(viewer.get(path + "/work-state"), 200) == work
        assert require(viewer.get(path + "/decisions"), 200) == decisions
        assert require(viewer.get(path + "/jobs"), 200) == viewer_jobs
        after = snapshot(viewer, path)
        after.pop("server_time")
        assert after == viewer_snapshot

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
            with pytest.raises(DomainError, match="больше не принимает"):
                discussions.decide(
                    conn,
                    project,
                    lead_id,
                    invitation,
                    "expired-round",
                    decision="accept",
                    expected_version=1,
                    expected_decision_version=1,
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
            discussions.propose_change(
                conn,
                project,
                lead_id,
                group,
                "prior-close",
                kind="close",
                expected_roster_version=roster(conn, group),
                now=NOW,
            )
            discussions.leave_or_remove(
                conn,
                project,
                lead_id,
                group,
                "remove",
                target=by_user[first_id],
                reason="Reviewed conduct",
                basis="communication",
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
            reopen = discussions.propose(
                conn,
                project,
                lead_id,
                issue,
                {by_user[first_id]},
                "bypass-reopen",
                reopen=True,
                now=NOW,
            )
            with pytest.raises(DomainError, match="найти"):
                discussions.invitation(conn, project, first_id, reopen, NOW)
            assert conn.execute("SELECT COUNT(*) FROM discussions").fetchone()[0] == 1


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
        assert conn.execute("PRAGMA user_version").fetchone() == (45,)
        assert conn.execute("SELECT id,original FROM case_versions").fetchall() == old
        assert (
            conn.execute("SELECT * FROM sync_events ORDER BY ordinal").fetchall() == before_events
        )
        assert conn.execute("SELECT count(*) FROM discussions").fetchone() == (0,)
        assert conn.execute("PRAGMA quick_check").fetchone() == ("ok",)
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()


def test_v22_upgrade_is_atomic_and_preserves_existing_dispute_and_blob(settings, monkeypatch):
    from sqlite3 import OperationalError

    from test_cases import upload

    from backend.database import store

    app = create_app(settings)
    db = app.state.auth.database
    with monkeypatch.context() as patch:
        patch.setattr(store, "SCHEMA_VERSION", 21)
        with browser(app) as lead, browser(app) as member:
            register(lead, "lead")
            register(member, "member")
            path, _, issue = work_issue(lead, member)
            people = {row["role"]: row["id"] for row in require(lead.get(path + "/members"), 200)}
            project = path.rsplit("/", 1)[-1]
            require(upload(lead, path, "upgrade.txt", b"v21 history", version=1), 201)
            with db.transaction(write=True) as repo:
                conn = repo.connection
                conn.execute(
                    "INSERT INTO discussions (id,project_id,issue_id,state) "
                    "VALUES ('g',?,?,'active')",
                    (project, issue),
                )
                conn.execute(
                    "INSERT INTO discussion_moderation VALUES ('case','g',?,?,?,?,?)",
                    (project, people["member"], people["teamlead"], "Prior decision", NOW),
                )

    def snapshot(conn):
        return [
            conn.execute("SELECT id,original FROM case_versions ORDER BY rowid").fetchall(),
            conn.execute(
                "SELECT id,discussion_id,project_id,target_id,author_id,reason,occurred_at "
                "FROM discussion_moderation"
            ).fetchall(),
        ]

    with db.transaction() as repo:
        original = snapshot(repo.connection)
        assert any(row[1] == b"v21 history" for row in original[0])
        assert original[1]
    with monkeypatch.context() as patch:
        patch.setattr(
            store, "PROBLEM_EPISODE_SCHEMA", (*store.PROBLEM_EPISODE_SCHEMA, "INVALID DDL")
        )
        with pytest.raises(OperationalError):
            db.initialize()
    with db.transaction() as repo:
        conn = repo.connection
        assert conn.execute("PRAGMA user_version").fetchone() == (21,)
        assert (
            conn.execute("SELECT 1 FROM sqlite_schema WHERE name='problem_recurrences'").fetchone()
            is None
        )
        assert (
            conn.execute(
                "SELECT 1 FROM sqlite_schema WHERE name='discussion_dispute_rounds'"
            ).fetchone()
            is None
        )
        assert snapshot(conn) == original
    with monkeypatch.context() as patch:
        patch.setattr(store, "SCHEMA_VERSION", 22)
        db.initialize()
    with monkeypatch.context() as patch:
        patch.setattr(store, "PERSONAL_DATA_SCHEMA", (*store.PERSONAL_DATA_SCHEMA, "INVALID DDL"))
        with pytest.raises(OperationalError):
            db.initialize()
    with db.transaction() as repo:
        conn = repo.connection
        assert conn.execute("PRAGMA user_version").fetchone() == (22,)
        assert snapshot(conn) == original
        assert not conn.execute(
            "SELECT name FROM sqlite_schema WHERE name IN ('project_governance','defense_records')"
        ).fetchall()
    db.initialize()
    db.initialize()
    with db.transaction() as repo:
        conn = repo.connection
        assert snapshot(conn) == original
        assert conn.execute("PRAGMA user_version").fetchone() == (45,)
        assert conn.execute("PRAGMA quick_check").fetchone() == ("ok",)
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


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

        monkeypatch.setenv("HAKAI_DISCUSSION_TTL_SECONDS", "120")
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
            assert (
                discussions.invitation(conn, project, first_id, canceled, NOW + 61)["expires_at"]
                == NOW + 180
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


@pytest.mark.parametrize("deferred", [False, True])
def test_third_creation_vote_uses_existing_group_and_fresh_period(settings, deferred):
    app = create_app(settings)
    db = app.state.auth.database
    with browser(app) as lead, browser(app) as first, browser(app) as late:
        lead_id = register(lead, "lead").json()["id"]
        first_id = register(first, "first").json()["id"]
        late_id = register(late, "late").json()["id"]
        path, _, issue = work_issue(lead, first)
        project = path.rsplit("/", 1)[-1]
        late_member = joined(lead, late, path)["id"]
        members = require(lead.get(path + "/members"), 200)
        by_user = {row["user_id"]: row["id"] for row in members}

        with db.transaction(write=True) as repo:
            conn = repo.connection
            proposal = discussions.propose(
                conn,
                project,
                lead_id,
                issue,
                {by_user[first_id], late_member},
                "create",
                join_self=True,
                now=NOW,
            )
            group = vote(conn, project, first_id, proposal, "first")["discussion_id"]
            lead_period = period(conn, group, by_user[lead_id])
            hidden = discussions.append(
                conn,
                project,
                lead_id,
                group,
                "before",
                "Before admission",
                expected_period=lead_period,
                now=NOW,
            )
            if deferred:
                declined = vote(conn, project, late_id, proposal, "defer", choice="defer")
                with pytest.raises(DomainError, match="Повторное приглашение"):
                    discussions.propose_change(
                        conn,
                        project,
                        lead_id,
                        group,
                        "again",
                        kind="join",
                        target=late_member,
                        now=NOW,
                        expected_roster_version=roster(conn, group),
                    )
                assert (
                    discussions.decide(
                        conn,
                        project,
                        late_id,
                        proposal,
                        "late",
                        decision="accept",
                        expected_version=declined["version"],
                        expected_decision_version=declined["decision_version"],
                        now=NOW,
                    )["discussion_id"]
                    == group
                )
            else:
                assert vote(conn, project, late_id, proposal, "late")["discussion_id"] == group
            assert discussions.history(conn, project, late_id, group) == []
            child = discussions.append(
                conn,
                project,
                lead_id,
                group,
                "after",
                "After admission",
                expected_period=lead_period,
                now=NOW,
                reply_to=hidden,
            )
            rows = discussions.history(conn, project, late_id, group)
            assert [(row["id"], row["reply_to"]) for row in rows] == [(child, None)]


def test_group_cursor_is_private_and_invalid_after_repeat_admission(settings):
    app = create_app(settings)
    db = app.state.auth.database
    with browser(app) as lead, browser(app) as first:
        lead_id = register(lead, "lead").json()["id"]
        first_id = register(first, "first").json()["id"]
        path, _, issue = work_issue(lead, first)
        project = path.rsplit("/", 1)[-1]
        members = {row["user_id"]: row["id"] for row in require(lead.get(path + "/members"), 200)}
        with db.transaction(write=True) as repo:
            conn = repo.connection
            proposal = discussions.propose(
                conn, project, lead_id, issue, {members[first_id]}, "open", join_self=True, now=NOW
            )
            group = vote(conn, project, first_id, proposal, "agree")["discussion_id"]
            lead_period = period(conn, group, members[lead_id])
            first_period = period(conn, group, members[first_id])
            for i in range(2):
                discussions.append(
                    conn,
                    project,
                    lead_id,
                    group,
                    f"msg-{i}",
                    f"Private {i}",
                    expected_period=lead_period,
                    now=NOW,
                )
            page = discussions.history_page(conn, project, first_id, group, limit=1)
            token = page["next_cursor"]
            assert token and page["messages"][0]["body"] == "Private 1"
            assert (
                discussions.history_page(conn, project, first_id, group, cursor=token, limit=1)[
                    "messages"
                ][0]["body"]
                == "Private 0"
            )
            with pytest.raises(DomainError, match="Позиция") as foreign:
                discussions.history_page(conn, project, lead_id, group, cursor=token)
            assert foreign.value.code == "cursor_invalid"

            discussions.leave_or_remove(
                conn, project, first_id, group, "leave", expected_period=first_period, now=NOW
            )
            with pytest.raises(DomainError) as gone:
                discussions.history_page(conn, project, first_id, group, cursor=token)
            with pytest.raises(DomainError) as missing:
                discussions.history_page(conn, project, first_id, str(issue), cursor=token)
            assert (gone.value.status, gone.value.code, gone.value.message) == (
                missing.value.status,
                missing.value.code,
                missing.value.message,
            )
            join = discussions.propose_change(
                conn,
                project,
                lead_id,
                group,
                "reinvite",
                kind="join",
                target=members[first_id],
                now=NOW,
                expected_roster_version=roster(conn, group),
            )
            vote(conn, project, first_id, join, "return")
            assert period(conn, group, members[first_id]) != first_period
            with pytest.raises(DomainError, match="Позиция"):
                discussions.history_page(conn, project, first_id, group, cursor=token)
            assert discussions.history_page(conn, project, first_id, group)["messages"] == []


@pytest.mark.parametrize("first_commit", ["withdraw", "accept"])
def test_accept_and_withdraw_in_each_commit_order(settings, first_commit):
    app = create_app(settings)
    db = app.state.auth.database
    with browser(app) as lead, browser(app) as member:
        lead_id = register(lead, "lead").json()["id"]
        member_id = register(member, "member").json()["id"]
        path, _, issue = work_issue(lead, member)
        project = path.rsplit("/", 1)[-1]
        target = next(
            row["id"]
            for row in require(lead.get(path + "/members"), 200)
            if row["user_id"] == member_id
        )
        with db.transaction(write=True) as repo:
            invitation = discussions.propose(
                repo.connection, project, lead_id, issue, {target}, "open", join_self=True, now=NOW
            )

        def withdraw():
            with db.transaction(write=True) as repo:
                return discussions.decide(
                    repo.connection,
                    project,
                    lead_id,
                    invitation,
                    "withdraw",
                    decision="withdraw",
                    expected_version=1,
                    expected_decision_version=1,
                    now=NOW,
                )

        def accept():
            with db.transaction(write=True) as repo:
                return vote(repo.connection, project, member_id, invitation, "accept")

        if first_commit == "withdraw":
            assert withdraw()["state"] == "pending"
            assert accept()["discussion_id"] is None
        else:
            assert accept()["state"] == "accepted"
            with pytest.raises(DomainError, match="выход"):
                withdraw()
        with db.transaction() as repo:
            count = repo.connection.execute("SELECT COUNT(*) FROM discussions").fetchone()[0]
            assert count == int(first_commit == "accept")


def test_empty_voluntary_archive_reopens_without_restoring_old_history(settings):
    app = create_app(settings)
    db = app.state.auth.database
    with browser(app) as lead, browser(app) as first:
        lead_id = register(lead, "lead").json()["id"]
        first_id = register(first, "first").json()["id"]
        path, _, issue = work_issue(lead, first)
        project = path.rsplit("/", 1)[-1]
        members = {row["user_id"]: row["id"] for row in require(lead.get(path + "/members"), 200)}
        with db.transaction(write=True) as repo:
            conn = repo.connection
            invite = discussions.propose(
                conn, project, lead_id, issue, {members[first_id]}, "open", join_self=True, now=NOW
            )
            group = vote(conn, project, first_id, invite, "agree")["discussion_id"]
            old_period = period(conn, group, members[lead_id])
            discussions.append(
                conn,
                project,
                lead_id,
                group,
                "old",
                "Old conversation",
                expected_period=old_period,
                now=NOW,
            )
            for actor in (first_id, lead_id):
                discussions.leave_or_remove(
                    conn,
                    project,
                    actor,
                    group,
                    "leave",
                    expected_period=period(conn, group, members[actor]),
                    now=NOW,
                )
            assert conn.execute("SELECT state FROM discussions").fetchone()[0] == "archived"
            with pytest.raises(DomainError, match="найти"):
                discussions.history(conn, project, lead_id, group)

            reopening = discussions.propose(
                conn, project, lead_id, issue, {members[first_id]}, "reopen", reopen=True, now=NOW
            )
            assert vote(conn, project, lead_id, reopening, "first-vote")["discussion_id"] is None
            assert vote(conn, project, first_id, reopening, "second-vote")["discussion_id"] == group
            assert period(conn, group, members[lead_id]) != old_period
            assert discussions.history_page(conn, project, lead_id, group)["messages"] == []


def test_project_exclusion_invalidates_close_votes_and_leaves_hold(settings):
    app = create_app(settings)
    db = app.state.auth.database
    with browser(app) as lead, browser(app) as first:
        lead_id = register(lead, "lead").json()["id"]
        first_id = register(first, "first").json()["id"]
        path, _, issue = work_issue(lead, first)
        project = path.rsplit("/", 1)[-1]
        members = {row["user_id"]: row["id"] for row in require(lead.get(path + "/members"), 200)}
        with db.transaction(write=True) as repo:
            conn = repo.connection
            invite = discussions.propose(
                conn, project, lead_id, issue, {members[first_id]}, "open", join_self=True, now=NOW
            )
            group = vote(conn, project, first_id, invite, "agree")["discussion_id"]
            close = discussions.propose_change(
                conn,
                project,
                lead_id,
                group,
                "close",
                kind="close",
                expected_roster_version=roster(conn, group),
                now=NOW,
            )
            vote(conn, project, lead_id, close, "first-to-close")

        removal = lead.delete(path + "/members/" + members[first_id])
        assert removal.status_code == 204, removal.text
        readmitted = joined(lead, first, path)
        assert readmitted["id"] == members[first_id]
        with db.transaction(write=True) as repo:
            conn = repo.connection
            assert discussions.invitation(conn, project, lead_id, close, NOW)["state"] == "stale"
            with pytest.raises(DomainError, match="найти"):
                discussions.history_page(conn, project, first_id, group)
            with pytest.raises(DomainError, match="модерации"):
                discussions.propose_change(
                    conn,
                    project,
                    lead_id,
                    group,
                    "close-again",
                    kind="close",
                    expected_roster_version=roster(conn, group),
                    now=NOW,
                )
            assert conn.execute("SELECT state FROM discussions").fetchone()[0] == "active"
            with pytest.raises(DomainError) as denied:
                discussions.propose_change(
                    conn,
                    project,
                    lead_id,
                    group,
                    "readmitted-project-member",
                    kind="join",
                    target=members[first_id],
                    expected_roster_version=roster(conn, group),
                    now=NOW,
                )
            assert denied.value.code == "proposal_not_open"


def test_prior_closing_dissent_survives_ballot_change_and_round_expiry(settings):
    app = create_app(settings)
    db = app.state.auth.database
    with browser(app) as lead, browser(app) as member:
        leader = register(lead, "lead").json()["id"]
        subject = register(member, "member").json()["id"]
        path, _, issue = work_issue(lead, member)
        project = path.rsplit("/", 1)[-1]
        people = {row["user_id"]: row["id"] for row in require(lead.get(path + "/members"), 200)}
        with db.transaction(write=True) as repo:
            conn = repo.connection
            invitation = discussions.propose(
                conn, project, leader, issue, {people[subject]}, "invite", join_self=True, now=NOW
            )
            group = vote(conn, project, subject, invitation, "accept")["discussion_id"]
            closing = discussions.propose_change(
                conn,
                project,
                leader,
                group,
                "close",
                kind="close",
                expected_roster_version=roster(conn, group),
                now=NOW,
                ttl=20,
            )
            vote(conn, project, subject, closing, "refuse", choice="refuse")
            discussions.decide(
                conn,
                project,
                subject,
                closing,
                "withdraw",
                decision="withdraw",
                expected_version=1,
                expected_decision_version=1,
                now=NOW + 1,
            )
            discussions.leave_or_remove(
                conn,
                project,
                leader,
                group,
                "remove-after-expiry",
                target=people[subject],
                reason="Safety incident",
                basis="safety",
                now=NOW + 21,
                expected_period=period(conn, group, people[subject]),
            )
            detail = conn.execute(
                """SELECT json_extract(context,'$.recorded_dissent'),
                          json_extract(context,'$.close_round_version')
                   FROM discussion_moderation WHERE discussion_id=?""",
                (group,),
            ).fetchone()
            assert tuple(detail) == (1, None)
            assert discussions.group_view(conn, project, leader, group)["hold"] is True
