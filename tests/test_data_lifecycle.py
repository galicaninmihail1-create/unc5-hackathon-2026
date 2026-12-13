"""Cross-feature DR-018 checks at issue, download, restore and erasure boundaries."""

from contextlib import ExitStack
from time import time

import pytest
from test_auth import browser, register
from test_conversations import messages, require, send, spaces
from test_execution import add, decision, route
from test_external_revocation import export_history
from test_governance import action, command, offer, votes
from test_hako_dialogue import setup_dialogue
from test_lobby import joined
from test_memberships import create
from test_package_handoffs import download, synthetic
from test_privacy_restore import apply, backup, login, reopen
from test_retention import snapshot

from backend.account_lifecycle import cleanup_transient_data, export_registry
from backend.api import personal_data


def test_private_export_ttl_checked_without_cleanup_and_at_purge_boundary(settings, monkeypatch):
    app, jobs, _, _ = setup_dialogue(settings)
    with browser(app) as owner:
        register(owner, "owner")
        path = create(owner)
        url = messages(path, spaces(owner, path)["private"])
        require(send(owner, url, "entry", "Private prompt kept only in the chat"), 201)
        now = int(time())
        monkeypatch.setattr(personal_data, "time", lambda: now)
        address = export_history(owner, path, "before")
        db = jobs.database
        with db.transaction() as repo:
            (entry,) = repo.connection.execute("SELECT * FROM personal_data_exports").fetchall()
            assert "Private prompt" not in str(entry)
        now += 86400 - 1
        assert cleanup_transient_data(db, now)["exports"] == 0
        assert "Private prompt" in owner.get(address).text
        now += 1
        expired = owner.get(address)
        assert require(expired, 409)["error"]["code"] == "export_expired"
        assert "Private prompt" not in expired.text
        active = export_history(owner, path, "new")
        assert cleanup_transient_data(db, now)["exports"] == 1
        assert owner.get(address).status_code == 404
        assert "Private prompt" in owner.get(active).text


def test_restored_package_chain_respects_revocation_and_independent_origin(settings, tmp_path):
    with ExitStack() as stack:
        app, path, task, _, lead, reader, _ = synthetic(stack, settings)
        db = app.state.auth.database
        url = path + "/work-packages"
        args = {"kind": "continuation", "task_id": task["id"], "tool": "codex"}
        task_url = route(path, task)
        require(decision(lead, task_url, "start", 1))
        first = require(command(lead, url, "first", **args))
        require(add(lead, task_url, 2, "Unresolved dependency"))
        delta = require(
            command(
                lead,
                url,
                "second",
                **args,
                previous_package_id=first["package_id"],
                previous_context_confirmed=True,
            )
        )
        separate = require(command(lead, url, "separate", **args))
        assert delta["manifest"]["context_mode"] == "delta"
        copy = backup(db, tmp_path)
        assert lead.delete(url + "/" + first["package_id"]).status_code == 204
        ledger = export_registry(db)
    apply(copy, ledger)
    restored = reopen(settings, copy)
    with browser(restored) as lead, browser(restored) as reader:
        login(lead, "lead")
        login(reader, "reader")
        for package in (first, delta):
            download(lead, path, package, 404)
        assert download(lead, path, separate) == separate
        download(reader, path, separate, 404)


def test_restoring_an_old_owner_requires_the_actual_transfer_decision(settings, tmp_path):
    app, jobs, _, _ = setup_dialogue(settings)
    with browser(app) as lead, browser(app) as successor:
        register(lead, "lead")
        actor = register(successor, "successor").json()["id"]
        path = create(lead)
        membership = joined(lead, successor, path)["id"]
        governance = path + "/governance"
        copy = backup(jobs.database, tmp_path)
        pending = offer(
            lead,
            governance,
            "ownership",
            "ownership",
            {"recipient_id": membership, "reason": "Agreed transfer"},
        )
        decided = votes([lead, successor], governance, pending, ["yes", "yes"], "decide")
        assert (
            action(successor, governance, decided, "responsibility", "accept")["status"]
            == "accepted"
        )
        assert require(successor.get(governance))["owner_id"] == actor
        registry = export_registry(jobs.database)
    original = snapshot(copy)
    with pytest.raises(ValueError, match="ownership"):
        apply(copy, registry)
    assert snapshot(copy) == original
    same = backup(jobs.database, tmp_path)
    apply(same, registry)
    with browser(reopen(settings, same)) as successor:
        login(successor, "successor")
        assert require(successor.get(governance))["owner_id"] == actor


@pytest.mark.parametrize("with_key", [True, False])
def test_old_package_link_stays_dead_after_cleanup_and_a_new_request(settings, with_key):
    with ExitStack() as stack:
        app, path, task, _, lead, _, _ = synthetic(stack, settings)
        db = app.state.auth.database
        url = path + "/work-packages"
        headers = {"Idempotency-Key": "repeat"} if with_key else {}
        args = {"kind": "task", "task_id": task["id"]}
        first = require(lead.post(url, headers=headers, json=args))
        old = url + "/" + first["package_id"]
        assert require(lead.post(url, headers=headers, json=args)) == first
        assert lead.delete(old).status_code == 204
        download(lead, path, first, 404)
        assert cleanup_transient_data(db, int(time()))["exports"] == 1
        fresh = require(lead.post(url, headers=headers, json=args))
        assert fresh["package_id"] != first["package_id"]
        assert download(lead, path, fresh) == fresh
        download(lead, path, first, 404)
        assert lead.get(old).status_code == 404


def test_previous_v39_receipt_still_serves_only_its_original_operation(settings):
    from backend.services import sync_feed
    from backend.services.work_support import digest

    with ExitStack() as stack:
        app, path, task, _, lead, other, _ = synthetic(stack, settings)
        db = app.state.auth.database
        url = path + "/work-packages"
        args = {"kind": "task", "task_id": task["id"]}
        current = require(command(lead, url, "legacy", **args))
        with db.transaction(write=True) as repo:
            conn = repo.connection
            row = conn.execute(
                """SELECT project_id,member_id,role,epoch,request_digest FROM package_receipts
                   WHERE id=?""",
                (current["package_id"],),
            ).fetchone()
            payload = [*row[:4], "key", "legacy"]
            previous = "p2." + digest(sync_feed.encode_cursor(conn, "package-receipt", payload))
            old_hash = row[-1].rsplit(":", 1)[-1]
            assert len(old_hash) == 64
            conn.execute(
                "UPDATE package_receipts SET id=?,request_digest=? WHERE id=?",
                (previous, old_hash, current["package_id"]),
            )
        previous_data = current | {"package_id": previous}
        assert download(lead, path, previous_data) == previous_data
        download(other, path, previous_data, 404)
        assert require(command(lead, url, "legacy", **args)) == previous_data
        assert command(lead, url, "legacy", **args, tool="cursor").status_code == 409
        assert lead.delete(url + "/" + previous).status_code == 204
        assert command(lead, url, "legacy", **args).status_code == 404
