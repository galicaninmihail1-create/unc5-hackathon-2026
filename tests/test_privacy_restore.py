"""DR-018/Q29. Restore disposable, closed SQLite copies before opening any API."""

import json
from contextlib import ExitStack, closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from test_account_lifecycle import ACCOUNT, DELETE, DELETE_BODY
from test_auth import ROOT, browser, credentials, register
from test_conversations import get_history, messages, require, send, spaces
from test_discussion_dialogue import group_message
from test_external_handoff import authorized
from test_external_projection import own_consent
from test_external_revocation import export_history, published, synthetic
from test_governance import command, offer
from test_group_lineage import arrange, revoke, share
from test_group_lineage import request as summary
from test_guest_lifecycle import GUEST, entry
from test_hako import run
from test_hako_dialogue import setup_dialogue, state_url
from test_hako_memory_runtime import CORRECTION, QUOTE, decide, listing, propose, start
from test_history_deletion import basis, clear
from test_lobby import joined
from test_memberships import approve, create, invite
from test_retention import snapshot

from backend.account_lifecycle import apply_registry, export_registry
from backend.database.store import Database
from backend.main import create_app
from backend.services import restore_privacy


def backup(db, tmp_path):
    copy = Database(str(tmp_path / "closed.sqlite3"))
    with closing(db.connect()) as original, closing(copy.connect()) as dest:
        original.backup(dest)
    return copy


def apply(db, registry):
    assert isinstance(
        apply_registry(db, json.loads(json.dumps(registry)), require_complete=True), int
    )
    with db.transaction() as repo:
        c = repo.connection
        assert c.execute("PRAGMA quick_check").fetchall() == [("ok",)]
        assert not c.execute("PRAGMA foreign_key_check").fetchall()
        assert not c.execute("SELECT 1 FROM sessions").fetchall()


def reopen(settings, db):
    return create_app(replace(settings, database_path=db.path))


def login(client, name):
    return require(client.post(ROOT + "/auth/login", json=credentials(name)))


def test_q29_memory_and_derivations_stay_withdrawn_after_restore(settings, tmp_path):
    app, jobs, reply, worker = setup_dialogue(settings)
    with browser(app) as owner, browser(app) as other:
        register(owner, "owner")
        register(other, "untouched")
        path = create(owner)
        joined(owner, other, path)
        private = messages(path, spaces(owner, path)["private"])
        peer = messages(path, spaces(other, path)["private"])
        original, _ = propose(owner, path, private, reply, worker)
        revised = require(decide(owner, path, original, "correct", "correct", body=CORRECTION))
        approved = require(decide(owner, path, revised, "accept", "approve"))
        other_item, _ = propose(other, path, peer, reply, worker)
        other_memory = require(decide(other, path, other_item, "accept", "keep"))
        _, job = start(owner, private, "reply", "Python tips")
        assert run(worker)
        response = published(owner, private, job)
        receipt = require(
            command(
                owner,
                path + "/data/exports",
                "mem",
                format="json",
                explicit_consent=True,
                sections=["personal_memory"],
            ),
            201,
        )
        download = path + "/data/exports/" + receipt["export_id"] + "/download"
        assert CORRECTION in owner.get(download).text
        _, queued = start(owner, private, "later", "I need Python help")
        copy = backup(jobs.database, tmp_path)
        stale = export_registry(jobs.database)
        retired = require(decide(owner, path, approved, "revoke", "withdraw"))
        assert CORRECTION not in str(retired)
        with jobs.database.transaction() as repo:
            texts = repo.connection.execute(
                "SELECT body FROM hako_memory_revisions WHERE id=?", (original["id"],)
            ).fetchall()
            assert len(texts) == 2 and QUOTE not in str(texts)
        registry = export_registry(jobs.database)
        raw = json.dumps(registry)
        for text in (
            CORRECTION,
            QUOTE,
            "Python tips",
            "untouched",
            credentials("owner")["password"],
            approved["id"],
            response,
        ):
            assert text not in raw
        previous = owner.cookies
    apply(copy, registry)
    apply(copy, registry)
    with pytest.raises(ValueError, match="Outdated"):
        apply(copy, stale)
    restored = reopen(settings, copy)
    with browser(restored) as owner, browser(restored) as other:
        owner.cookies.update(previous)
        assert owner.get(ACCOUNT).status_code == 401
        login(owner, "owner")
        login(other, "untouched")
        assert listing(other, path) == [other_memory]
        assert listing(owner, path)[0]["state"] == "deleted"
        assert CORRECTION not in str(listing(owner, path))
        assert response not in str(get_history(owner, private))
        for item in (job, queued):
            assert require(owner.get(state_url(private, item)))["state"] == "stale"
        assert owner.get(download).status_code == 409
        assert decide(owner, path, approved, "accept", "retry").status_code == 409
        assert require(send(owner, private, "new", "Fresh manual input"), 201)


def test_snapshot_is_bound_to_database_and_cannot_omit_withdrawals(settings, tmp_path, monkeypatch):
    app, jobs, reply, worker = setup_dialogue(settings)
    with browser(app) as owner:
        register(owner, "owner")
        path = create(owner)
        chat = messages(path, spaces(owner, path)["private"])
        propose(owner, path, chat, reply, worker)
        copy = backup(jobs.database, tmp_path)
        require(clear(owner, path, basis(owner, path)))
        current = export_registry(jobs.database)
    unrelated = Database(str(tmp_path / "unrelated.sqlite3"))
    unrelated.initialize()
    before = snapshot(copy)
    for invalid in (
        {"accounts": [], "format": current["format"]},
        current | {"withdrawals": []},
        current | {"proof": "0" * 64},
        export_registry(unrelated),
        current | {"issued_at_ns": False},
    ):
        with pytest.raises(ValueError):
            apply(copy, invalid)
        assert snapshot(copy) == before

    def fail(*args):
        raise RuntimeError("interrupted restore")

    with monkeypatch.context() as fault:
        fault.setattr(restore_privacy, "_snapshot", fail)
        with pytest.raises(RuntimeError, match="interrupted restore"):
            apply(copy, current)
    assert snapshot(copy) == before
    apply(copy, current)
    with copy.transaction() as repo:
        for table in ("chat_messages", "hako_memory_revisions", "ai_jobs"):
            assert not repo.connection.execute(f"SELECT 1 FROM {table}").fetchall()


def test_restore_never_reissues_old_external_grant_or_private_export(settings, tmp_path):
    with authorized(settings) as (jobs, lead, path, url, job, reply):
        assert run(synthetic(jobs, reply))
        item = published(lead, url, job)
        download = export_history(lead, path, "personal")
        copy = backup(jobs.database, tmp_path)
        own_consent(lead, path, version=1, allow=False)
        own_consent(lead, path, version=2)
        assert lead.delete(download.removesuffix("/download")).status_code == 204
        current = export_registry(jobs.database)
    apply(copy, current)
    with browser(reopen(settings, copy)) as lead:
        login(lead, "lead")
        assert item not in str(get_history(lead, url))
        assert require(lead.get(state_url(url, job)))["state"] == "stale"
        assert lead.get(download).status_code == 404
        assert (
            require(
                lead.get(path + "/external-processing/operations/consent?operation=conversation")
            )["status"]
            != "allowed"
        )
        with copy.transaction() as repo:
            c = repo.connection
            assert c.execute("SELECT invalidated_at FROM external_processing_receipts").fetchone()[
                0
            ]
            assert (
                c.execute(
                    "SELECT count(*) FROM external_processing_consents WHERE allowed=1"
                ).fetchone()[0]
                == 2
            )


def test_restore_denies_superseded_guest_recovery_and_revoked_invites(settings, tmp_path):
    app, jobs, _, _ = setup_dialogue(settings)
    with browser(app) as lead, browser(app) as guest, browser(app) as recovered:
        register(lead, "lead")
        path = create(lead)
        ticket = invite(lead, path, "member")
        joined_guest = require(entry(guest, ticket["token"]), 201)
        require(approve(lead, path, {"id": joined_guest["membership_id"]}))
        old = {"recovery_secret": joined_guest["recovery_secret"]}
        second = invite(lead, path, "member")
        copy = backup(jobs.database, tmp_path)
        require(recovered.post(GUEST + "/recover", json=old))
        assert lead.delete(path + "/invitations/" + second["id"]).status_code == 204
        current = export_registry(jobs.database)
        assert old["recovery_secret"] not in str(current)
        assert second["token"] not in str(current)
    apply(copy, current)
    with browser(reopen(settings, copy)) as guest:
        assert guest.post(GUEST + "/recover", json=old).status_code == 404
        assert entry(guest, second["token"]).status_code == 404


def test_restore_retires_delegation_and_deleted_project_without_touching_others(settings, tmp_path):
    app, jobs, _, _ = setup_dialogue(settings)
    with browser(app) as lead, browser(app) as mentor:
        register(lead, "lead")
        register(mentor, "advisor")
        path = create(lead)
        doomed = create(lead, "Deleted project")
        mid = joined(lead, mentor, path, "mentor")["id"]
        governance = path + "/governance"
        grant = offer(
            lead,
            governance,
            "delegate",
            "delegate",
            dict(
                recipient_id=mid,
                scope="team_mentor",
                reason="Work",
                expires_at=(datetime.now(UTC) + timedelta(days=2)).isoformat(),
            ),
        )
        address = governance + "/delegations/" + grant["result_ref"]
        require(command(mentor, address + "/accept", "accept", expected_version=1))
        assert mentor.get(path + "/mentor/summary").status_code == 200
        copy = backup(jobs.database, tmp_path)
        require(command(lead, address + "/revoke", "revoke", expected_version=2))
        assert lead.delete(doomed).status_code == 204
        registry = export_registry(jobs.database)
    apply(copy, registry)
    with browser(reopen(settings, copy)) as mentor:
        login(mentor, "advisor")
        assert mentor.get(path).status_code == 200
        assert mentor.get(path + "/mentor/summary").status_code == 404
        assert mentor.get(path + "/defense").status_code == 404
        with copy.transaction() as repo:
            assert repo.connection.execute("SELECT id FROM projects").fetchall() == [
                (path.split("/")[-1],)
            ]


def test_restore_retires_group_excerpt_and_its_summary_only(settings, tmp_path):
    with ExitStack() as stack:
        app, jobs, reply, worker, path, group, (lead, member, _), ids = arrange(stack, settings)
        grant, source = share(member, path, group, ids)
        q = group_message(lead, group, "q", "Summary")
        job = require(summary(lead, group, q, [grant]), 202)
        assert run(worker)
        old = published(lead, group + "/messages", job)
        copy = backup(jobs.database, tmp_path)
        revoke(member, path, grant)
        registry = export_registry(jobs.database)
        assert source["selected"] not in str(registry)
    apply(copy, registry)
    with browser(reopen(settings, copy)) as lead:
        login(lead, "person0")
        assert not require(lead.get(group + "/excerpts"))
        history = require(lead.get(group + "/messages"))["messages"]
        assert [m["id"] for m in history] == [q["id"]] and old not in str(history)


@pytest.mark.parametrize("event", ["leave", "remove", "reentry"])
def test_restore_never_reactivates_an_earlier_membership_epoch(settings, tmp_path, event):
    app, jobs, _, _ = setup_dialogue(settings)
    with browser(app) as lead, browser(app) as member:
        register(lead, "lead")
        register(member, "member")
        path = create(lead)
        item = joined(lead, member, path)
        copy = backup(jobs.database, tmp_path)
        if event == "remove":
            assert lead.delete(path + "/members/" + item["id"]).status_code == 204
        else:
            assert member.post(path + "/leave").status_code == 204
            if event == "reentry":
                joined(lead, member, path)
        current = export_registry(jobs.database)
    if event == "reentry":
        before = snapshot(copy)
        with pytest.raises(ValueError, match="membership"):
            apply(copy, current)
        assert snapshot(copy) == before
        return
    apply(copy, current)
    with browser(reopen(settings, copy)) as member:
        login(member, "member")
        assert member.get(path).status_code == 404
        assert member.get(path + "/snapshot").status_code == 404


def test_delete_account_removes_private_reply_but_keeps_asker_and_shared_work(settings):
    app, jobs, _, _ = setup_dialogue(settings)
    with browser(app) as lead, browser(app) as member, browser(app) as mentor:
        register(lead, "lead")
        register(member, "member")
        register(mentor, "mentor")
        path = create(lead)
        joined(lead, member, path)
        mid = joined(lead, mentor, path, "mentor")["id"]
        address = path + "/governance"
        grant = offer(
            lead,
            address,
            "delegate",
            "delegate",
            dict(
                recipient_id=mid,
                scope="team_mentor",
                reason="Review",
                expires_at=(datetime.now(UTC) + timedelta(days=1)).isoformat(),
            ),
        )
        require(
            command(
                mentor,
                address + "/delegations/" + grant["result_ref"] + "/accept",
                "accept",
                expected_version=1,
            )
        )
        questions = path + "/mentor/questions"
        ask = require(command(member, questions, "question", text="Own question"), 201)
        url = questions + "/" + ask["question_id"]
        require(
            command(mentor, url + "/reply", "reply", expected_version=1, text="Private mentor text")
        )
        assert mentor.request("DELETE", DELETE, json=DELETE_BODY).status_code == 204
        current = require(member.get(url))
        assert current["text"] == "Own question" and current["answer"] is None
        assert "Private mentor text" not in str(current) and current["version"] == 3
        assert require(lead.get(url))["text"] == "Own question"


@pytest.mark.parametrize("erase_actor", [True, False])
def test_restore_preserves_charges_since_backup_without_relinking_deleted_actor(
    settings, tmp_path, erase_actor
):
    scope = "project" if erase_actor else "actor"
    config = {f"hako_{scope}_daily_requests": 1}
    app, jobs, reply, worker = setup_dialogue(settings, **config)
    with browser(app) as lead, browser(app) as member:
        register(lead, "lead")
        actor = register(member, "member").json()["id"]
        path = create(lead)
        joined(lead, member, path)
        other = create(lead, "Separate")
        copy = backup(jobs.database, tmp_path)
        url = messages(path, spaces(member, path)["private"])
        _, job = start(member, url, "use", "Synthetic work after creating the backup")
        assert run(worker)
        assert require(member.get(state_url(url, job)))["state"] == "succeeded"
        if erase_actor:
            assert member.request("DELETE", DELETE, json=DELETE_BODY).status_code == 204
        ledger = export_registry(jobs.database)
        assert len(ledger["daily_usage"]) == 1
        assert actor not in str(ledger["daily_usage"]) and job["id"] not in str(ledger)
        assert "Synthetic work" not in str(ledger)
        assert (ledger["daily_usage"][0][5] is None) is erase_actor
    apply(copy, ledger)
    apply(copy, ledger)
    with copy.transaction() as repo:
        c = repo.connection
        assert c.execute(
            "SELECT job_id,charged_project_id,charged_actor_id,outcome FROM ai_usage"
        ).fetchall() == [(None, path.split("/")[-1], None if erase_actor else actor, "received")]
        assert not c.execute("SELECT 1 FROM hako_actor_turns").fetchall()
    restored, _, fake, worker = setup_dialogue(replace(settings, database_path=copy.path), **config)
    with browser(restored) as lead, browser(restored) as member:
        login(lead, "lead")
        person = lead if erase_actor else member
        if not erase_actor:
            login(member, "member")
        url = messages(path, spaces(person, path)["private"])
        _, next_job = start(person, url, "retry", "Retry after restore")
        assert run(worker)
        denied = require(person.get(state_url(url, next_job)))
        assert (denied["state"], denied["error_code"]) == ("failed", "ai_unavailable")
        fake.assert_not_awaited()
        unrelated = messages(other, spaces(lead, other)["private"])
        _, allowed = start(lead, unrelated, "ok", "Unrelated work")
        assert run(worker)
        assert require(lead.get(state_url(unrelated, allowed)))["state"] == "succeeded"
        fake.assert_awaited_once()


def test_restore_cli_requires_complete_registry(settings, tmp_path, monkeypatch, capsys):
    import sys

    from backend.account_lifecycle import main

    app, jobs, _, _ = setup_dialogue(settings)
    with browser(app) as lead:
        register(lead, "lead")
        path = create(lead)
        url = messages(path, spaces(lead, path)["private"])
        require(send(lead, url, "manual", "Delete on closed copy"), 201)
        copy = backup(jobs.database, tmp_path)
        require(clear(lead, path, basis(lead, path)))
    monkeypatch.setattr(sys, "argv", ["restore", "--db", str(jobs.database.path), "export"])
    main()
    exported = json.loads(capsys.readouterr().out)
    assert exported["withdrawals"] and "Delete on closed copy" not in str(exported)
    source = tmp_path / "ledger.json"
    monkeypatch.setattr(
        sys, "argv", ["restore", "--db", str(copy.path), "apply", "--registry", str(source)]
    )
    source.write_text(json.dumps({k: exported[k] for k in ("format", "accounts")}))
    with pytest.raises(ValueError, match="invalid restore registry"):
        main()
    source.write_text(json.dumps(exported))
    main()
    assert "Applied deletion records: 0" in capsys.readouterr().out
    with copy.transaction() as repo:
        assert not repo.connection.execute("SELECT 1 FROM chat_messages").fetchall()


@pytest.mark.parametrize("kind", ["help", "practice"])
def test_restore_never_reissues_withdrawn_human_requests(settings, tmp_path, kind):
    from test_execution import route
    from test_hako_proactive import notices
    from test_voluntary_practice import cards as sessions
    from test_voluntary_practice import choose, current, interest
    from test_work_support import cards, instant, problem, respond, team

    with ExitStack() as stack:
        app, path, (root, child), (lead, member, _) = team(stack, settings)
        db = app.state.auth.database
        if kind == "help":
            problem(lead, route(path, root))
            respond(lead, path, cards(lead, path)[0], "request_specialist", until=instant())
            assert cards(member, path)[0]["contact_state"] == "requested"
            copy = backup(db, tmp_path)
            respond(lead, path, cards(lead, path)[0], "withdraw")
        else:
            interest(member, path, child)
            choose(member, path, current(member, path), "ask_manager", explicit_consent=True)
            assert current(lead, path)["roles"] == ["manager"]
            copy = backup(db, tmp_path)
            choose(member, path, current(member, path), "stop")
        registry = export_registry(db)
    apply(copy, registry)
    apply(copy, registry)
    restored = reopen(settings, copy)
    with browser(restored) as lead, browser(restored) as member:
        login(lead, "support0")
        login(member, "support1")
        assert not cards(member, path)
        assert not sessions(lead, path)
        if kind == "practice":
            assert current(member, path)["state"] == "stale"
        for client in (lead, member):
            assert not notices(
                client, path.split("/")[-1], {"work_help_request", "work_capacity_request"}
            )


def test_restored_team_receipt_remains_invalid_after_transient_membership(settings, tmp_path):
    from test_external_projection import grant, permit
    from test_external_revocation import ask, revoked

    app, jobs, reply, _ = setup_dialogue(settings)
    with browser(app) as lead, browser(app) as newcomer:
        register(lead, "lead")
        register(newcomer, "newcomer")
        path = create(lead)
        url = messages(path, spaces(lead, path)["team"])
        permit(lead, path)
        own_consent(lead, path)
        job = ask(lead, url, "roster")
        grant(lead, path, job)
        assert run(synthetic(jobs, reply))
        response = published(lead, url, job)
        copy = backup(jobs.database, tmp_path)
        guest = joined(lead, newcomer, path)
        assert lead.delete(path + "/members/" + guest["id"]).status_code == 204
        revoked(lead, url, job)
        registry = export_registry(jobs.database)
    apply(copy, registry)
    with browser(reopen(settings, copy)) as lead:
        login(lead, "lead")
        revoked(lead, url, job)
        assert response not in str(get_history(lead, url))


def test_history_marker_preserves_later_messages_and_their_fresh_export(settings, tmp_path):
    app, jobs, _, _ = setup_dialogue(settings)
    with browser(app) as owner:
        register(owner, "owner")
        path = create(owner)
        private = messages(path, spaces(owner, path)["private"])
        require(send(owner, private, "old", "Old private entry"), 201)
        first = export_history(owner, path, "before")
        require(clear(owner, path, basis(owner, path)))
        require(send(owner, private, "new", "New private entry"), 201)
        fresh = export_history(owner, path, "after")
        copy = backup(jobs.database, tmp_path)
        registry = export_registry(jobs.database)
    apply(copy, registry)
    apply(copy, registry)
    with browser(reopen(settings, copy)) as owner:
        login(owner, "owner")
        assert owner.get(first).status_code == 404
        assert send(owner, private, "old", "Old private entry").status_code == 409
        data = require(owner.get(fresh))
        assert "New private entry" in str(data) and "Old private entry" not in str(data)


def test_history_marker_predating_thread_in_backup_reserves_erased_range(settings, tmp_path):
    app, jobs, _, _ = setup_dialogue(settings)
    with browser(app) as owner:
        register(owner, "owner")
        path = create(owner)
        url = messages(path, spaces(owner, path)["private"])
        copy = backup(jobs.database, tmp_path)
        require(send(owner, url, "old", "Old private entry"), 201)
        require(clear(owner, path, basis(owner, path)))
        registry = export_registry(jobs.database)
    apply(copy, registry)
    with browser(reopen(settings, copy)) as owner:
        login(owner, "owner")
        assert send(owner, url, "old", "Old private entry").status_code == 409
        require(send(owner, url, "new", "New private entry"), 201)
        with copy.transaction() as repo:
            assert repo.connection.execute("SELECT sequence FROM chat_messages").fetchall() == [
                (2,)
            ]
        require(clear(owner, path, basis(owner, path), key="delete-again"))
        assert not get_history(owner, url)["messages"]
