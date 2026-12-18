"""D08. Force conflicting HTTP and worker operations into a known local order."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from threading import Event

import pytest
from test_account_lifecycle import DELETE, DELETE_BODY
from test_auth import browser, register
from test_conversations import get_history, messages, require, send, spaces
from test_external_handoff import authorized, charged, restart
from test_external_revocation import export_history, synthetic
from test_governance import command, offer
from test_hako import run
from test_hako_dialogue import setup_dialogue
from test_history_deletion import basis, clear
from test_lobby import joined, save_skills
from test_memberships import create
from test_privacy_restore import apply, backup, login
from test_shared_feedback import final
from test_work_support import team

from backend.account_lifecycle import export_registry


@contextmanager
def suspended(monkeypatch, owner, name, request, *, before=False):
    """Stop only the first invocation. The other session uses the normal implementation."""
    called, release = Event(), Event()
    method = getattr(owner, name)

    def intercept(*args, **kwargs):
        if called.is_set():
            return method(*args, **kwargs)
        if not before:
            value = method(*args, **kwargs)
        called.set()
        assert release.wait(12)
        return method(*args, **kwargs) if before else value

    with monkeypatch.context() as patch, ThreadPoolExecutor(max_workers=1) as pool:
        patch.setattr(owner, name, intercept)
        result = pool.submit(request)
        try:
            assert called.wait(10)
            yield result
        finally:
            release.set()


@pytest.mark.parametrize("target", ["account", "history"])
@pytest.mark.parametrize("phase", ["begin_handoff", "complete"])
def test_erasure_ordered_against_dispatch_and_publication(settings, monkeypatch, target, phase):
    with authorized(settings) as (jobs, lead, path, url, job, reply):
        old = export_history(lead, path, "before")
        owner = require(lead.get("/api/v1/auth/me"))["id"]
        worker = synthetic(jobs, reply)
        with suspended(monkeypatch, jobs, phase, lambda: run(worker), before=True) as running:
            if target == "account":
                assert lead.request("DELETE", DELETE, json=DELETE_BODY).status_code == 204
            else:
                require(clear(lead, path, basis(lead, path)))
            assert lead.get(old).status_code == (401 if target == "account" else 404)
        assert running.result()
        jobs.clock.move(jobs.lease_seconds + 1)
        assert not run(synthetic(restart(jobs), reply))
        sent = phase == "complete"
        assert reply.await_count == int(sent) and charged(jobs) == int(sent)
        with jobs.database.transaction() as repo:
            c = repo.connection
            assert not c.execute("SELECT id FROM ai_jobs").fetchall()
            assert not c.execute("SELECT 1 FROM chat_messages").fetchall()
            assert not c.execute("SELECT 1 FROM external_processing_receipts").fetchall()
            assert c.execute("""SELECT job_id,charged_actor_id,charged_project_id,outcome
                                FROM ai_usage""").fetchall() == [
                (
                    None,
                    None if target == "account" else owner,
                    path.split("/")[-1],
                    "received" if sent else "not_sent",
                )
            ]
            assert c.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.parametrize("change", ["account", "source", "reentry", "withdraw"])
def test_download_after_initial_acl_rechecks_current_consent_and_session(
    settings, monkeypatch, change
):
    app, jobs, _, _ = setup_dialogue(settings)
    with browser(app) as lead, browser(app) as owner, browser(app) as other:
        register(lead, "lead")
        register(owner, "owner")
        login(other, "owner")
        path = create(lead)
        joined(lead, owner, path)
        url = messages(path, spaces(owner, path)["private"])
        require(send(owner, url, "msg", "Canary only for owner before release"), 201)
        download = export_history(owner, path, "before")
        assert "Canary" in owner.get(download).text
        with suspended(
            monkeypatch, app.state.auth, "project_role", lambda: owner.get(download)
        ) as read:
            if change == "account":
                assert other.request("DELETE", DELETE, json=DELETE_BODY).status_code == 204
            elif change == "reentry":
                assert other.post(path + "/leave").status_code == 204
                joined(lead, other, path)
            elif change == "source":
                require(send(other, url, "another", "Changed version"), 201)
            else:
                assert other.delete(download.removesuffix("/download")).status_code == 204
        result = read.result()
        assert (
            result.status_code
            == {"account": 401, "source": 409, "reentry": 404, "withdraw": 404}[change]
        )
        assert "Canary" not in result.text
        assert lead.get(download).status_code == 404


@pytest.mark.parametrize("change", ["permission", "version", "destination"])
def test_transfer_rechecks_both_sides_in_mutation(settings, monkeypatch, change):
    app, _, _, _ = setup_dialogue(settings)
    with browser(app) as lead, browser(app) as member, browser(app) as second:
        register(lead, "lead")
        register(member, "member")
        login(second, "member")
        path = create(lead)
        mid = joined(lead, member, path)["id"]
        target = create(member)
        require(save_skills(member, path, preferred_directions=["Backend"]))
        data = dict(
            source_project_id=path.split("/")[-1],
            source_version=1,
            expected_version=0,
            fields=["preferred_directions"],
            explicit_consent=True,
        )

        def transfer():
            return command(member, target + "/data/transfers", "transfer", **data)

        with suspended(monkeypatch, app.state.auth, "project_role", transfer) as pending:
            if change == "permission":
                assert lead.delete(path + "/members/" + mid).status_code == 204
            elif change == "version":
                require(save_skills(second, path, 1, preferred_directions=["Changed"]))
            else:
                require(save_skills(second, target, preferred_directions=["Unrelated"]))
        assert pending.result().status_code == (404 if change == "permission" else 409)
        destination = require(member.get(target + "/skills/me"))
        assert destination["version"] == int(change == "destination")
        assert destination["data"]["preferred_directions"] == (
            ["Unrelated"] if change == "destination" else []
        )


@pytest.mark.parametrize("erase_first", [False, True])
def test_same_private_history_on_two_devices_preserves_later_input(
    settings, monkeypatch, erase_first
):
    app, jobs, _, _ = setup_dialogue(settings)
    with browser(app) as owner, browser(app) as second:
        register(owner, "owner")
        login(second, "owner")
        path = create(owner)
        url = messages(path, spaces(owner, path)["private"])
        require(send(owner, url, "original", "Original entry"), 201)
        confirmed = basis(owner, path)

        def erase():
            return clear(owner, path, confirmed)

        def append():
            return send(second, url, "later", "Later entry")

        first, delayed = (erase, append) if erase_first else (append, erase)
        with suspended(monkeypatch, app.state.auth, "project_role", delayed) as pending:
            require(first(), 200 if erase_first else 201)
        require(pending.result(), 201 if erase_first else 409)
        assert [x["body"] for x in get_history(owner, url)["messages"]] == (
            ["Later entry"] if erase_first else ["Later entry", "Original entry"]
        )
        with jobs.database.transaction() as repo:
            assert repo.connection.execute(
                "SELECT COUNT(*) FROM privacy_revocations WHERE kind='history'"
            ).fetchone() == (int(erase_first),)


def test_archive_refuses_delayed_writes_and_outdated_restore(settings, monkeypatch):
    with ExitStack() as stack:
        app, path, _, (lead, member, _) = team(stack, settings)
        second = stack.enter_context(browser(app))
        login(second, "support0")
        assert final(lead, path)["status"] == "accepted"
        url = messages(path, spaces(member, path)["private"])
        restore = path + "/defense/epilogue/restore"

        def archive(version):
            result = offer(
                lead,
                path + "/governance",
                f"freeze-{version}",
                "archive_project",
                {"expected_archive_version": version},
            )
            assert result["status"] == "accepted"

        def old_restore():
            return second.post(restore, json={"expected_archive_version": 1})

        with suspended(
            monkeypatch, app.state.auth, "project_role", lambda: send(member, url, "inflight")
        ) as update:
            archive(0)
        assert require(update.result(), 409)["error"]["code"] == "project_archived"
        with suspended(monkeypatch, app.state.auth, "project_role", old_restore) as delayed:
            assert (
                require(lead.post(restore, json={"expected_archive_version": 1}))["archive_version"]
                == 2
            )
            require(send(member, url, "reopened", "Permitted historical note"), 201)
            archive(2)
        assert require(delayed.result(), 409)["error"]["code"] == "version_conflict"
        state = require(lead.get(path + "/defense/epilogue"))
        assert state["archive_version"] == 3 and state["archived_at"]
        assert [m["body"] for m in get_history(member, url)["messages"]] == [
            "Permitted historical note"
        ]
        assert send(member, url, "late").status_code == 409
        with app.state.auth.database.transaction() as repo:
            assert not repo.connection.execute(
                "SELECT id FROM ai_jobs WHERE state IN ('queued','running')"
            ).fetchall()


def test_restore_serializes_replays_of_older_and_newer_registry(settings, tmp_path):
    from threading import Barrier

    from backend.account_lifecycle import apply_registry

    app, jobs, _, _ = setup_dialogue(settings)
    with browser(app) as owner:
        register(owner, "owner")
        path = create(owner)
        url = messages(path, spaces(owner, path)["private"])
        require(send(owner, url, "a", "Erasure survives concurrent restore"), 201)
        db = backup(jobs.database, tmp_path)
        stale = export_registry(jobs.database)
        require(clear(owner, path, basis(owner, path)))
        current = export_registry(jobs.database)
    barrier = Barrier(3)

    def restore(ledger):
        barrier.wait(10)
        try:
            return apply_registry(db, ledger, require_complete=True)
        except ValueError as exc:
            assert ledger is stale and "Outdated" in str(exc)
            return "outdated"

    with ThreadPoolExecutor(max_workers=3) as pool:
        old, latest, replay = [pool.submit(restore, value) for value in (stale, current, current)]
        assert latest.result(10) == replay.result(10) == 0
        assert old.result(10) in (0, "outdated")
    with pytest.raises(ValueError, match="Outdated"):
        apply(db, stale)
    with db.transaction() as repo:
        c = repo.connection
        assert not c.execute("SELECT id FROM chat_messages").fetchall()
        assert c.execute(
            "SELECT count(*) FROM privacy_revocations WHERE kind='history'"
        ).fetchone() == (1,)
        assert c.execute("PRAGMA quick_check").fetchall() == [("ok",)]
        assert not c.execute("PRAGMA foreign_key_check").fetchall()


@pytest.mark.parametrize("kind", ["history", "work", "defense", "epilogue"])
def test_wal_download_cannot_pass_a_committed_withdrawal_before_source_validation(
    settings, monkeypatch, kind
):
    """Start a second writer at the last gap between session and source validation."""
    from contextlib import closing
    from sqlite3 import SQLITE_BUSY, OperationalError

    from backend.services import sync_feed

    with ExitStack() as stack:
        app, path, (_, task), (_, reader, _) = team(stack, settings)
        db = app.state.auth.database
        other = stack.enter_context(browser(app))
        login(other, "support1")
        with closing(db.connect()) as c:
            assert c.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        params = {}
        if kind == "history":
            private = messages(path, spaces(reader, path)["private"])
            require(send(reader, private, "entry", "Old secret export"), 201)
            url = export_history(reader, path, "before")
        elif kind == "work":
            package = require(
                command(reader, path + "/work-packages", "p", kind="task", task_id=task["id"])
            )
            url = path + "/work-packages/" + package["package_id"] + "/download"
            params = {"version": package["version"]}
        else:
            endpoint = path + "/defense/" + ("epilogue" if kind == "epilogue" else "package")
            scope = {} if kind == "epilogue" else {"scope": "private"}
            current = require(reader.get(endpoint, params=scope))
            params = (scope or {"format": "json"}) | {"expected_basis": current["basis"]}
            url = endpoint + "/download"

        def download():
            return reader.get(url, params=params)

        expected = require(download())
        with suspended(monkeypatch, sync_feed, "authenticate", download) as response:
            # SQLite's WAL allows a second connection to commit during a stale read.
            # Probe a writer with zero wait to distinguish actual transaction order.
            with closing(db.connect()) as writer:
                writer.execute("PRAGMA busy_timeout=0")
                try:
                    writer.execute("BEGIN IMMEDIATE")
                except OperationalError as error:
                    assert error.sqlite_errorcode == SQLITE_BUSY
                    download_first = True
                else:
                    writer.rollback()
                    download_first = False
            if not download_first:
                assert other.post(path + "/leave").status_code == 204
        if download_first:
            assert require(response.result()) == expected
            assert other.post(path + "/leave").status_code == 204
        else:
            denied = response.result()
            assert denied.status_code == 404
            assert not denied.headers.get("content-disposition")
        assert download().status_code == 404


def test_attachment_download_rechecks_revoked_session_in_file_transaction(settings, monkeypatch):
    from test_auth import ROOT
    from test_execution import route
    from test_results import move, revision

    with ExitStack() as stack:
        app, path, (task, _), (lead, other, _) = team(stack, settings)
        url = route(path, task)
        require(move(lead, url, "start", 1))
        criterion = task["criteria"][0]["id"]
        result, _ = revision(lead, path, url, 2, criterion)
        attachments = result + "/attachments"
        item = require(
            lead.post(
                attachments,
                params={"filename": "report.log", "criterion_id": criterion, "expected_version": 3},
                content=b"Scoped result material",
                headers={"Idempotency-Key": "report-log"},
            ),
            201,
        )
        url = attachments + "/" + item["id"]
        shared = stack.enter_context(browser(app))
        shared.cookies.update(other.cookies)
        assert other.get(url).content == b"Scoped result material"
        with suspended(
            monkeypatch, app.state.auth, "project_role", lambda: other.get(url)
        ) as pending:
            assert shared.post(ROOT + "/auth/logout").status_code == 204
        result = pending.result()
        assert result.status_code == 401
        assert b"Scoped result material" not in result.content
        assert lead.get(url).content == b"Scoped result material"
