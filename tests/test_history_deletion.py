"""An owner's withdrawal retires dependent data but preserves shared work."""

from contextlib import ExitStack
from uuid import UUID, uuid4

import pytest
from test_auth import browser, register
from test_conversations import get_history, messages, require, send, spaces
from test_discussion_dialogue import group_message
from test_external_handoff import authorized, charged, restart
from test_external_revocation import export_history, published, synthetic
from test_governance import command
from test_group_lineage import arrange, result, share
from test_group_lineage import request as summary
from test_hako import run
from test_hako_dialogue import setup_dialogue, state_url
from test_hako_memory_runtime import decide, listing, propose, start
from test_lobby import joined
from test_memberships import create
from test_sync import feed, snapshot

from backend.services import sync_publish


def basis(client, path):
    response = client.get(path + "/data/personal-history")
    data = require(response)
    assert response.headers["cache-control"] == "no-store"
    assert set(data) == {"scope", "object_id", "version"} and len(data["version"]) == 64
    return {
        "scope": data["scope"],
        "object_id": data["object_id"],
        "expected_version": data["version"],
        "confirm_deletion": True,
    }


def clear(client, path, body, key="erase"):
    return client.request(
        "DELETE", path + "/data/personal-history", json=body, headers={"Idempotency-Key": key}
    )


def test_delete_bound_to_owner_latest_private_revision_and_action(settings):
    app, jobs, reply, worker = setup_dialogue(settings)
    with browser(app) as lead, browser(app) as owner, browser(app) as mentor:
        for i, client in enumerate((lead, owner, mentor)):
            register(client, f"actor{i}")
        path = create(lead)
        member = joined(lead, owner, path)["id"]
        joined(lead, mentor, path, "mentor")
        private = messages(path, spaces(owner, path)["private"])
        team = messages(path, spaces(lead, path)["team"])
        other = messages(path, spaces(lead, path)["private"])
        require(send(lead, other, "first", "Untouched"), 201)
        require(send(owner, team, "first", "Team work"), 201)
        item, source = propose(owner, path, private, reply, worker)
        body = basis(owner, path)
        assert (
            clear(lead, path, body).status_code
            == clear(lead, path, body | {"object_id": str(uuid4())}).status_code
            == 404
        )
        assert clear(mentor, path, body).status_code == 403
        assert (
            clear(owner, path, body | {"object_id": spaces(owner, path)["team"]}).status_code == 404
        )
        for flag in (1, "yes", False, None):
            assert clear(owner, path, body | {"confirm_deletion": flag}).status_code == 422
        require(decide(owner, path, item, "accept", "save"))
        assert clear(owner, path, body).status_code == 409
        stale = basis(owner, path)
        follow, job = start(owner, private, "follow", "Python follow-up")
        assert clear(owner, path, stale).status_code == 409
        cursor = get_history(owner, private, limit=1)["next_cursor"]
        assert cursor
        download = export_history(owner, path, "history")
        profile = require(
            command(owner, path + "/data/exports", "profile", format="json", explicit_consent=True),
            201,
        )
        scope = basis(owner, path)
        peer_before = snapshot(lead, path)["cursor"]
        own_before = snapshot(owner, path)["cursor"]
        receipt = require(clear(owner, path, scope))
        assert UUID(receipt["receipt_id"]) and receipt["status"] == "deleted"
        assert set(receipt) == {"receipt_id", "status"}
        assert get_history(owner, private) == {"messages": [], "next_cursor": None}
        assert owner.get(private, params={"cursor": cursor}).status_code == 409
        assert listing(owner, path) == []
        assert owner.get(download).status_code == 404
        assert (
            owner.get(path + "/data/exports/" + profile["export_id"] + "/download").status_code
            == 200
        )
        assert owner.get(state_url(private, job)).status_code == 404
        assert not run(worker)
        assert get_history(lead, other)["messages"][0]["body"] == "Untouched"
        assert get_history(owner, team)["messages"][0]["body"] == "Team work"
        assert feed(lead, path, peer_before)["events"] == []
        changed = feed(owner, path, own_before)["events"]
        assert {e["kind"] for e in changed} == {"chat_changed", "memory_changed"}
        for forbidden in (source["id"], follow["id"], item["id"], job["id"], scope["object_id"]):
            assert forbidden not in str(changed)
        assert send(owner, private, "first", "I prefer Python").status_code == 409
        assert send(owner, private, "old-parent", reply_to=source["id"]).status_code == 404
        fresh = require(send(owner, private, "fresh", "New current content"), 201)
        assert require(clear(owner, path, scope)) == receipt
        assert clear(owner, path, basis(owner, path)).status_code == 409
        assert clear(owner, path, scope, "different").status_code == 409
        assert get_history(owner, private)["messages"] == [fresh]
        with jobs.database.transaction() as repo:
            conn = repo.connection
            assert not conn.execute("SELECT id FROM ai_jobs").fetchall()
            assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
            floor = conn.execute(
                "SELECT private_floor FROM chat_admissions WHERE membership_id=?", (member,)
            ).fetchone()[0]
            assert floor >= 3
            assert (
                conn.execute(
                    "SELECT sequence FROM chat_messages WHERE id=?", (fresh["id"],)
                ).fetchone()[0]
                > floor
            )
            markers = str(conn.execute("SELECT * FROM privacy_revocations").fetchall())
            assert (
                "I prefer Python" not in markers
                and "follow" not in markers
                and "first" not in markers
            )


def test_private_deletion_removes_summary_access_and_preserves_unrelated_group_messages(settings):
    with ExitStack() as stack:
        app, jobs, fake, worker, path, group, (lead, member, outside), ids = arrange(
            stack, settings
        )
        joined(lead, outside, path)
        grant, inputs = share(member, path, group, ids)
        question = group_message(lead, group, "q", "Summarize")
        before_answer = require(lead.get(group + "/messages"))["messages"]
        assert len(before_answer) == 1 and before_answer[0]["id"] == question["id"]
        job = require(summary(lead, group, question, [grant]), 202)
        assert run(worker)
        response = published(lead, group + "/messages", job)
        document = require(result(lead, group, ids, "result", response), 201)
        assert require(member.get(group + "/results")) == [document]
        before = snapshot(outside, path)["cursor"]
        require(clear(member, path, basis(member, path)))
        assert feed(outside, path, before)["events"] == []
        for person in (lead, member):
            assert require(person.get(group + "/excerpts")) == []
            assert require(person.get(group + "/results")) == []
            assert person.get(group + "/results/" + document["id"]).status_code == 404
            assert require(person.get(group + "/messages"))["messages"] == before_answer
            assert person.get(group + "/excerpts/" + grant).status_code == 404
        assert require(lead.get(state_url(group + "/messages", job)))["state"] == "stale"
        assert inputs["selected"] not in str(snapshot(lead, path))


def test_history_delete_preserves_spent_project_budget_and_removes_source_permissions(settings):
    with authorized(settings) as (jobs, lead, path, url, job, reply):
        assert run(synthetic(jobs, reply))
        assert published(lead, url, job)
        assert charged(jobs) == 1
        require(clear(lead, path, basis(lead, path)))
        assert charged(restart(jobs)) == 1
        with jobs.database.transaction() as repo:
            conn = repo.connection
            assert conn.execute(
                "SELECT job_id,charged_project_id,outcome FROM ai_usage"
            ).fetchall() == [(None, path.rsplit("/", 1)[1], "received")]
            for table in ("external_processing_receipts", "ai_jobs", "chat_messages"):
                assert not conn.execute(f"SELECT 1 FROM {table}").fetchall()
            assert not conn.execute(
                "SELECT 1 FROM external_processing_consents WHERE scope='projection_source'"
            ).fetchall()
            assert (
                conn.execute("SELECT count(*) FROM external_processing_consents").fetchone()[0] == 2
            )


def test_delete_history_rollback_never_loses_existing_rows(settings, monkeypatch):
    app, jobs, reply, worker = setup_dialogue(settings)
    with browser(app) as owner:
        register(owner, "owner")
        path = create(owner)
        url = messages(path, spaces(owner, path)["private"])
        item, _ = propose(owner, path, url, reply, worker)
        body = basis(owner, path)
        before = get_history(owner, url)

        def fail(*args):
            raise RuntimeError("synthetic event failure")

        with monkeypatch.context() as fault:
            fault.setattr(sync_publish, "publish", fail)
            with pytest.raises(RuntimeError, match="synthetic event failure"):
                clear(owner, path, body)
        assert get_history(owner, url) == before
        assert listing(owner, path) == [item]
        assert basis(owner, path) == body
        require(clear(owner, path, body))
        assert not listing(owner, path)
