"""Offline dialogue acceptance through HTTP, the shared worker and SQLite."""

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier, Event
from unittest.mock import AsyncMock

import pytest
from conftest import drop_group_dialogue, drop_problem_merges, drop_scoped_usage
from test_auth import browser, register
from test_conversations import get_history, messages, require, send, spaces
from test_execution import materialize
from test_hako import Clock, Fake, run
from test_lobby import joined
from test_memberships import create
from test_planning import before_event
from test_results import write
from test_sync import feed, snapshot, watch
from test_verification import CriticalFake, critical_plan, prepare

from backend.ai.case_analysis import AnalysisReply
from backend.ai.hako_core import compose_prompt
from backend.ai.provider import GigaChatProvider
from backend.database import store
from backend.main import create_app
from backend.services import sync_publish
from backend.services.errors import DomainError
from backend.services.hako_worker import Worker

REPLY = AnalysisReply('{"body":"Synthetic Hako answer"}', 31, 7, 38)


def setup_dialogue(settings, *, offline=True, **kwargs):
    config = replace(settings, hako_enabled=True, gigachat_free_quota_confirmed=True, **kwargs)
    app = create_app(config, planning_clock=before_event, offline_dialogue=offline)
    jobs = app.state.hako_jobs
    jobs.clock = Clock()
    reply = AsyncMock(return_value=REPLY)
    return app, jobs, reply, Worker.for_local_provider(jobs, Fake(), offline_reply=reply)


def request(client, url, source, key="answer"):
    return client.post(f"{url}/{source['id']}/answer", headers={"Idempotency-Key": key})


def state_url(url, job):
    return url.removesuffix("/messages") + "/answers/" + job["id"]


def context(prompt):
    return json.loads(json.loads(prompt.user)["untrusted_context"])


@pytest.mark.parametrize("kind", ["private", "team"])
def test_scoped_http_dialogue_and_follow_up(settings, kind):
    app, jobs, fake, worker = setup_dialogue(settings)
    with browser(app) as lead, browser(app) as member, browser(app) as mentor:
        register(lead, "lead")
        register(member, "member")
        register(mentor, "mentor")
        path = create(lead)
        team = messages(path, spaces(lead, path)["team"])
        outside = create(member, "Separate project")
        foreign = messages(outside, spaces(member, outside)["private"])
        require(send(member, foreign, "foreign", "Separate project message"), 201)
        require(send(lead, team, "before", "Before admission"), 201)
        joined(lead, member, path)
        joined(lead, mentor, path, "mentor")
        own = spaces(member, path)
        url = messages(path, own[kind])
        lead_private = messages(path, spaces(lead, path)["private"])
        require(send(lead, lead_private, "hidden", "Another person's private message"), 201)
        if kind == "team":
            require(send(member, messages(path, own["private"]), "other", "Member private"), 201)
        visible = require(send(lead if kind == "team" else member, url, "visible", "Allowed"), 201)
        source = require(send(member, url, "source", "Synthetic current question"), 201)
        assert not run(worker)
        assert fake.await_count == 0
        if kind == "team":
            assert request(member, url, visible).status_code == 404
        if kind == "private":
            # Use a distinct source for the assertions below and keep one active request.
            earlier = require(request(member, url, visible), 202)
            require(member.post(state_url(url, earlier) + "/cancel"))
        before_member, before_lead = snapshot(member, path), snapshot(lead, path)
        lead_work = require(lead.get(path + "/work-state"))
        lead_watch = watch(lead, path)
        job = require(request(member, url, source, "current"), 202)
        assert job["state"] == "queued" and job["response_id"] is None
        detail = state_url(url, job)
        assert require(request(member, url, source, "current"), 202) == job
        assert request(member, url, source, "second-key").status_code == 409
        assert lead.get(detail).status_code == 404
        assert lead.post(detail + "/cancel").status_code == 404
        assert mentor.get(detail).status_code == 403
        assert member.get(detail.replace(path, outside)).status_code == 404
        assert member.get(path + "/jobs").json() == []
        assert member.get(path + "/jobs/" + job["id"]).status_code == 404
        assert lead.post(path + "/jobs/" + job["id"] + "/cancel").status_code == 404
        assert feed(member, path, before_member["cursor"])["events"] == []
        assert run(worker) and not run(worker)
        prompt = fake.await_args.args[0]
        projected = context(prompt)
        if kind == "private":
            assert projected.pop("memory") == []
        assert projected == {
            "request": source["body"],
            "history": [{"author_kind": "participant", "body": "Allowed"}],
            "history_truncated": kind == "team",
            "task": None,
        }
        assert source["body"] not in prompt.system
        assert "Обязательные политики" in prompt.system
        assert prompt.versions.operation == "conversation"
        complete = require(member.get(detail))
        answer = get_history(member, url)["messages"][0]
        assert complete["state"] == "succeeded" and complete["response_id"] == answer["id"]
        assert answer["author_kind"] == "hako" and answer["author_id"] is None
        assert answer["reply_to"] == source["id"]
        own_events = feed(member, path, before_member["cursor"])["events"]
        assert [(event["kind"], event["visibility"]) for event in own_events] == [
            ("chat_changed", "personal" if kind == "private" else "team")
        ]
        for value in (job["id"], source["id"], answer["id"], source["body"], answer["body"]):
            assert value not in json.dumps(own_events)
        if kind == "private":
            after = snapshot(lead, path)
            assert all(
                after[field] == value
                for field, value in before_lead.items()
                if field != "server_time"
            )
            assert feed(lead, path, before_lead["cursor"])["events"] == []
            assert require(lead.get(path + "/work-state")) == lead_work
            assert watch(lead, path) == lead_watch
        else:
            assert get_history(lead, url)["messages"][0] == answer
        assert request(member, url, answer, "chain").status_code == 404
        assert send(member, url, "spoof", author_kind="hako").status_code == 422
        follow_up = require(send(member, url, "follow", "Follow-up"), 201)
        require(request(member, url, follow_up, "follow"), 202)
        assert run(worker) and fake.await_count == 2
        assert context(fake.await_args.args[0])["history"][-1] == {
            "author_kind": "hako",
            "body": answer["body"],
        }
    with jobs.database.transaction() as repo:
        assert repo.connection.execute("SELECT COUNT(*) FROM ai_proposals").fetchone() == (0,)
        assert repo.connection.execute(
            "SELECT purpose,outcome,total_tokens FROM ai_usage"
        ).fetchall() == [("generate", "received", 38), ("generate", "received", 38)]


@pytest.mark.parametrize("kind", ["private", "team"])
@pytest.mark.parametrize("when", ["before_dispatch", "before_save"])
def test_membership_revoked_at_worker_boundaries(settings, monkeypatch, kind, when):
    app, jobs, fake, worker = setup_dialogue(settings)
    reached, release = Event(), Event()
    authorize = jobs.authorize_dispatch

    def before_dispatch(*args, **kwargs):
        reached.set()
        assert release.wait(5)
        return authorize(*args, **kwargs)

    async def before_save(_prompt):
        reached.set()
        assert await asyncio.to_thread(release.wait, 5)
        return REPLY

    if when == "before_dispatch":
        monkeypatch.setattr(jobs, "authorize_dispatch", before_dispatch)
    else:
        fake.side_effect = before_save
    with browser(app) as lead, browser(app) as member, ThreadPoolExecutor(max_workers=1) as pool:
        register(lead, "lead")
        register(member, "member")
        path = create(lead)
        joined(lead, member, path)
        url = messages(path, spaces(member, path)[kind])
        source = require(send(member, url, "source"), 201)
        job = require(request(member, url, source), 202)
        work = pool.submit(run, worker)
        try:
            assert reached.wait(5)
            assert member.post(path + "/leave").status_code == 204
        finally:
            release.set()
        assert work.result(timeout=5)
        assert member.get(state_url(url, job)).status_code == 404
    with jobs.database.transaction() as repo:
        conn = repo.connection
        assert conn.execute("SELECT state FROM ai_jobs").fetchone() == ("stale",)
        assert conn.execute("SELECT response_id FROM chat_answer_jobs").fetchone() == (None,)
        assert conn.execute("SELECT outcome FROM ai_usage").fetchone() == (
            "not_sent" if when == "before_dispatch" else "received",
        )
    assert fake.await_count == int(when == "before_save")


def test_task_projection_and_staleness(settings):
    app, jobs, fake, worker = setup_dialogue(settings)
    with browser(app) as lead:
        register(lead, "lead")
        path, approved, (root, child) = materialize(lead)
        url = messages(path, spaces(lead, path)["private"])
        source = require(send(lead, url, "root", task_id=root["id"]), 201)
        require(request(lead, url, source), 202)
        assert run(worker)
        assert context(fake.await_args.args[0])["task"] == {
            "title": root["title"],
            "revision": approved["version"],
        }
        assert get_history(lead, url)["messages"][0]["task_id"] == root["id"]
        source = require(send(lead, url, "child", task_id=child["id"]), 201)
        job = require(request(lead, url, source, "child"), 202)
        with jobs.database.transaction(write=True) as repo:
            repo.connection.execute(
                "UPDATE plan_versions SET state='draft', draft_id=NULL WHERE id=?",
                (approved["id"],),
            )
        assert not run(worker)
        assert require(lead.get(state_url(url, job)))["state"] == "stale"
        assert fake.await_count == 1


def test_concurrent_idempotency_lease_recovery_and_bounded_history(settings):
    app, jobs, fake, worker = setup_dialogue(settings)
    with browser(app) as lead, ThreadPoolExecutor(max_workers=2) as pool:
        register(lead, "lead")
        path = create(lead)
        url = messages(path, spaces(lead, path)["private"])
        for index in range(14):
            require(send(lead, url, str(index), str(index)), 201)
        source = require(send(lead, url, "source"), 201)
        barrier = Barrier(2)

        def concurrent():
            barrier.wait(timeout=5)
            return require(request(lead, url, source), 202)

        left, right = (pool.submit(concurrent) for _ in range(2))
        job = left.result(timeout=5)
        assert right.result(timeout=5) == job
        abandoned = jobs.claim(dialogue=True)
        assert abandoned and abandoned[0] == job["id"]
        jobs.clock.move(jobs.lease_seconds + 1)
        assert not run(worker)
        jobs.clock.move(10)
        require(send(lead, url, "later", "Later message"), 201)
        assert run(worker)
        asyncio.run(worker.run(*abandoned))
        assert not run(worker) and fake.await_count == 1
        data = context(fake.await_args.args[0])
        assert data["history_truncated"]
        assert [entry["body"] for entry in data["history"]] == list(map(str, range(2, 14)))
        assert [m["author_kind"] for m in get_history(lead, url)["messages"]].count("hako") == 1
        assert require(request(lead, url, source), 202)["state"] == "succeeded"
        with jobs.database.transaction() as repo:
            assert repo.connection.execute("SELECT COUNT(*) FROM ai_jobs").fetchone() == (1,)


def test_failed_publication_rolls_back_reply_and_event_without_resending(settings, monkeypatch):
    app, jobs, fake, worker = setup_dialogue(settings)
    publish = sync_publish.publish

    def failing_event(*args, **kwargs):
        publish(*args, **kwargs)
        raise RuntimeError("Injected event failure")

    with browser(app) as lead:
        register(lead, "lead")
        path = create(lead)
        url = messages(path, spaces(lead, path)["private"])
        source = require(send(lead, url, "source"), 201)
        job = require(request(lead, url, source), 202)
        before = snapshot(lead, path)
        with monkeypatch.context() as patch:
            patch.setattr(sync_publish, "publish", failing_event)
            with pytest.raises(RuntimeError, match="Injected event failure"):
                run(worker)
        assert get_history(lead, url)["messages"] == [source]
        assert feed(lead, path, before["cursor"])["events"] == []
        assert require(lead.get(state_url(url, job)))["state"] == "running"
        jobs.clock.move(jobs.lease_seconds + 1)
        assert not run(worker) and fake.await_count == 1
        assert require(lead.get(state_url(url, job)))["state"] == "failed"


@pytest.mark.parametrize("limit, expected", [(1, "failed"), (2, "succeeded")])
def test_repair_uses_independent_reservation_and_public_budget_error(settings, limit, expected):
    app, jobs, fake, worker = setup_dialogue(settings, hako_daily_requests=limit)
    fake.side_effect = [AnalysisReply('{"body":"first","body":"second"}', 1, 1, 2), REPLY]
    with browser(app) as lead:
        register(lead, "lead")
        path = create(lead)
        url = messages(path, spaces(lead, path)["team"])
        source = require(send(lead, url, "source"), 201)
        job = require(request(lead, url, source), 202)
        assert run(worker) and not run(worker)
        state = require(lead.get(state_url(url, job)))
        assert state["state"] == expected
        assert fake.await_count == limit
        assert state["error_code"] == ("ai_unavailable" if limit == 1 else None)
        assert len(get_history(lead, url)["messages"]) == limit
    with jobs.database.transaction() as repo:
        assert (
            repo.connection.execute("SELECT purpose FROM ai_usage ORDER BY rowid").fetchall()
            == [("generate",), ("repair",)][:limit]
        )


def test_default_worker_and_external_adapter_cannot_send_dialogue(settings):
    app, jobs, fake, _ = setup_dialogue(settings, offline=False)
    transport = AsyncMock()
    provider = GigaChatProvider(jobs.settings, transport)
    with browser(app) as lead:
        register(lead, "lead")
        path = create(lead)
        for kind, thread in spaces(lead, path).items():
            url = messages(path, thread)
            source = require(send(lead, url, kind), 201)
            job = require(request(lead, url, source), 202)
            assert (job["state"], job["error_code"]) == ("failed", "ai_unavailable")
            assert require(lead.get(state_url(url, job))) == job
            assert get_history(lead, url)["messages"] == [source]
    assert not run(Worker(jobs, provider))
    with pytest.raises(DomainError) as error:
        asyncio.run(provider.send_prompt(compose_prompt("conversation", context="Synthetic input")))
    assert error.value.code == "ai_unavailable"
    transport.generate_reply.assert_not_awaited()
    fake.assert_not_awaited()


def test_upgrade_v15_preserves_chat_critical_review_and_queue_after_rollback(settings, monkeypatch):
    app, jobs, _, _ = setup_dialogue(settings)
    db = jobs.database
    with monkeypatch.context() as patch:
        patch.setattr(store, "SCHEMA_VERSION", 15)
        patch.setattr(store, "migrate_memory", lambda conn: None)

        def seed_usage(conn):
            if not any(
                row[1] == "conversation" for row in conn.execute("PRAGMA table_info(ai_usage)")
            ):
                conn.execute("ALTER TABLE ai_usage ADD COLUMN conversation INTEGER DEFAULT 0")

        patch.setattr(store, "migrate_dialogue", seed_usage)
        with browser(app) as lead, browser(app) as reviewer:
            register(lead, "lead")
            user = register(reviewer, "reviewer").json()
            path, _, (root, _) = materialize(
                lead, member=reviewer, change=critical_plan(lead, user["id"])
            )
            _, result, _, _ = prepare(lead, path, root)
            critical = result + "/critical-review"
            pending = require(write(lead, critical, "before-upgrade", expected_version=5), 202)
            assert run(Worker.for_local_provider(jobs, CriticalFake()))
            assert require(lead.get(critical))["state"] == "completed"
            url = messages(path, spaces(lead, path)["private"])
            source = require(send(lead, url, "legacy", "Existing v15 history"), 201)
            identity = dict(lead.cookies)
    with db.transaction(write=True) as repo:
        repo.connection.execute("ALTER TABLE ai_usage DROP COLUMN conversation")
        legacy_fields = [r[1] for r in repo.connection.execute("PRAGMA table_info(ai_jobs)")]

    def dump():
        with db.transaction() as repo:
            conn = repo.connection
            tables = (
                "chat_messages",
                "ai_jobs",
                "ai_usage",
                "ai_proposals",
                "critical_review_requests",
                "sync_events",
            )
            saved = {
                table: conn.execute(f"SELECT rowid,* FROM {table} ORDER BY rowid").fetchall()
                for table in tables
                if table != "ai_usage"
            }
            if conn.execute("PRAGMA user_version").fetchone()[0] >= 42:
                # The sole additive job column is null on every local v15 job.
                # Compare rowid and every original field unchanged as before.
                fields = [r[1] for r in conn.execute("PRAGMA table_info(ai_jobs)")]
                assert fields == [*legacy_fields, "external_seal"]
                assert not conn.execute("SELECT * FROM external_processing_receipts").fetchall()
                assert all(row[-1] is None for row in saved["ai_jobs"])
                saved["ai_jobs"] = [row[:-1] for row in saved["ai_jobs"]]
            saved["ai_usage"] = conn.execute(
                """SELECT rowid,id,job_id,attempt_token,purpose,reserved_at,completed_at,outcome,
                   prompt_tokens,completion_tokens,total_tokens FROM ai_usage ORDER BY rowid"""
            ).fetchall()
            return saved

    seeded = dump()
    assert all(seeded.values())
    migrate = store.migrate_dialogue

    def fail_after_ddl(conn):
        migrate(conn)
        raise RuntimeError("Injected v16 migration failure")

    with monkeypatch.context() as patch:
        patch.setattr(store, "migrate_dialogue", fail_after_ddl)
        with pytest.raises(RuntimeError, match="Injected v16 migration failure"):
            db.initialize()
    assert dump() == seeded
    with db.transaction() as repo:
        conn = repo.connection
        assert conn.execute("PRAGMA user_version").fetchone() == (15,)
        assert (
            conn.execute("SELECT name FROM sqlite_master WHERE name='chat_answer_jobs'").fetchone()
            is None
        )

    db.initialize()
    db.initialize()
    assert dump() == seeded
    with browser(app, cookies=identity) as lead:
        assert get_history(lead, url)["messages"] == [source]
        replay = require(write(lead, critical, "before-upgrade", expected_version=5), 202)
        assert replay["id"] == pending["id"] and replay["state"] == "succeeded"
    with db.transaction() as repo:
        conn = repo.connection
        assert conn.execute("PRAGMA user_version").fetchone() == (42,)
        assert conn.execute("PRAGMA quick_check").fetchone() == ("ok",)
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()
        assert conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchone() == (119,)


def test_shared_budget_enforced_without_project_availability_signal(settings):
    app, jobs, fake, worker = setup_dialogue(settings, hako_daily_requests=1)
    with browser(app) as lead, browser(app) as reviewer:
        register(lead, "lead")
        user = register(reviewer, "reviewer").json()
        path, _, (root, _) = materialize(
            lead, member=reviewer, change=critical_plan(lead, user["id"])
        )
        _, result, _, _ = prepare(lead, path, root)
        critical = result + "/critical-review"
        before = require(lead.get(critical))
        assert before["state"] == "not_requested"
        private = messages(path, spaces(reviewer, path)["private"])
        source = require(send(reviewer, private, "question"), 201)
        require(request(reviewer, private, source), 202)
        assert run(worker) and fake.await_count == 1
        assert require(lead.get(critical)) == before

        legacy_provider = CriticalFake()
        require(write(lead, critical, "ask-review", expected_version=5), 202)
        assert run(Worker(jobs, legacy_provider))
        assert legacy_provider.calls == []
        assert require(lead.get(critical))["error_code"] == "ai_unavailable"


def test_ownership_transfer_does_not_grant_private_job_access(settings):
    app, _, _, worker = setup_dialogue(settings)
    with browser(app) as lead, browser(app) as member:
        register(lead, "lead")
        register(member, "member")
        path = create(lead)
        membership = joined(lead, member, path)
        url = messages(path, spaces(lead, path)["private"])
        source = require(send(lead, url, "question"), 201)
        job = require(request(lead, url, source), 202)
        detail = state_url(url, job)
        assert member.get(detail).status_code == 404
        require(lead.post(path + "/transfer-ownership", json={"member_id": membership["id"]}))
        assert member.get(detail).status_code == 404
        assert member.post(detail + "/cancel").status_code == 404
        assert not run(worker)
        assert require(lead.get(detail))["state"] == "stale"


def test_cancel_after_repair_reservation_prevents_second_send(settings, monkeypatch):
    app, jobs, fake, worker = setup_dialogue(settings)
    fake.return_value = AnalysisReply('{"body":null}', 5, 1, 6)
    authorize = jobs.authorize_dispatch
    reserved, canceled = Event(), Event()

    def before_dispatch(*args, repair, **kwargs):
        if repair:
            reserved.set()
            assert canceled.wait(5)
        return authorize(*args, repair=repair, **kwargs)

    monkeypatch.setattr(jobs, "authorize_dispatch", before_dispatch)
    with browser(app) as lead, ThreadPoolExecutor(max_workers=1) as pool:
        register(lead, "lead")
        path = create(lead)
        url = messages(path, spaces(lead, path)["private"])
        source = require(send(lead, url, "question"), 201)
        job = require(request(lead, url, source), 202)
        detail = state_url(url, job)
        work = pool.submit(run, worker)
        try:
            assert reserved.wait(5)
            assert require(lead.get(detail))["state"] == "running"
            assert require(lead.post(detail + "/cancel"))["state"] == "canceled"
        finally:
            canceled.set()
        assert work.result(timeout=5) and fake.await_count == 1
        assert get_history(lead, url)["messages"] == [source]
    with jobs.database.transaction() as repo:
        assert repo.connection.execute(
            "SELECT purpose,outcome FROM ai_usage ORDER BY rowid"
        ).fetchall() == [("generate", "invalid_schema"), ("repair", "not_sent")]


def test_team_reply_uses_only_history_available_to_every_reader(settings):
    app, _, fake, worker = setup_dialogue(settings)
    marker = "synthetic history marker"

    async def echo_only_if_in_context(prompt):
        # The synthetic provider derives its result solely from the inspected projection.
        value = marker if marker in json.dumps(context(prompt)) else "No shared basis"
        return AnalysisReply(json.dumps({"body": value}), 31, 7, 38)

    fake.side_effect = echo_only_if_in_context
    with browser(app) as lead, browser(app) as late:
        register(lead, "lead")
        register(late, "late")
        path = create(lead)
        url = messages(path, spaces(lead, path)["team"])
        require(send(lead, url, "before", marker), 201)
        joined(lead, late, path)
        source = require(send(lead, url, "source", "What did we learn?"), 201)
        require(request(lead, url, source), 202)
        assert run(worker)
        assert [row["body"] for row in get_history(late, url)["messages"]] == [
            "No shared basis",
            source["body"],
        ]


def test_team_derived_answers_preserve_transitive_history_boundary(settings):
    app, jobs, fake, worker = setup_dialogue(settings)
    marker = "synthetic history marker"

    async def echo_only_if_in_context(prompt):
        value = marker if marker in json.dumps(context(prompt)) else "No shared basis"
        return AnalysisReply(json.dumps({"body": value}), 31, 7, 38)

    fake.side_effect = echo_only_if_in_context
    with browser(app) as lead, browser(app) as late:
        register(lead, "lead")
        register(late, "late")
        path = create(lead)
        url = messages(path, spaces(lead, path)["team"])
        require(send(lead, url, "before", marker), 201)
        first = require(send(lead, url, "first", "First question"), 201)
        require(request(lead, url, first, "first"), 202)
        assert run(worker)
        reply = get_history(lead, url)["messages"][0]
        assert reply["body"] == marker

        # Move the first source beyond the context window. Only its derived answer is in range.
        for index in range(11):
            require(send(lead, url, f"padding-{index}", "Unrelated"), 201)
        second = require(send(lead, url, "second", "Second question"), 201)
        require(request(lead, url, second, "second"), 202)
        assert run(worker)
        derived = get_history(lead, url)["messages"][0]
        assert derived["body"] == marker
        with jobs.database.transaction() as repo:
            basis = repo.connection.execute(
                "SELECT first_sequence,source_ids FROM chat_team_answer_basis WHERE response_id=?",
                (derived["id"],),
            ).fetchone()
        assert basis[0] == 1
        assert reply["id"] in json.loads(basis[1])

        joined(lead, late, path)
        third = require(send(lead, url, "third", "Third question"), 201)
        require(request(lead, url, third, "third"), 202)
        assert run(worker)
        assert [row["body"] for row in get_history(late, url)["messages"]] == [
            "No shared basis",
            third["body"],
        ]
        assert send(late, url, "hidden-reply", reply_to=derived["id"]).status_code == 404


@pytest.mark.parametrize("when", ["before_dispatch", "before_save"])
def test_team_answer_is_stale_when_recipient_rejoins(settings, monkeypatch, when):
    app, jobs, fake, worker = setup_dialogue(settings)
    reached, release = Event(), Event()
    authorize = jobs.authorize_dispatch

    def before_dispatch(*args, **kwargs):
        reached.set()
        assert release.wait(5)
        return authorize(*args, **kwargs)

    async def before_save(_prompt):
        reached.set()
        assert await asyncio.to_thread(release.wait, 5)
        return REPLY

    if when == "before_dispatch":
        monkeypatch.setattr(jobs, "authorize_dispatch", before_dispatch)
    else:
        fake.side_effect = before_save
    with browser(app) as lead, browser(app) as recipient, ThreadPoolExecutor(max_workers=1) as pool:
        register(lead, "lead")
        register(recipient, "recipient")
        path = create(lead)
        joined(lead, recipient, path)
        url = messages(path, spaces(lead, path)["team"])
        source = require(send(lead, url, "source", "Question for the original audience"), 201)
        job = require(request(lead, url, source), 202)
        future = pool.submit(run, worker)
        try:
            assert reached.wait(5)
            assert recipient.post(path + "/leave").status_code == 204
            joined(lead, recipient, path)
        finally:
            release.set()
        future.result(timeout=5)
        state = require(lead.get(state_url(url, job)))
        assert state["state"] == "stale"
        assert state["response_id"] is None
        assert get_history(recipient, url)["messages"] == []
        assert fake.await_count == (when == "before_save")


def test_v18_legacy_team_reply_retained_but_not_served_or_reused(settings, monkeypatch):
    from sqlite3 import OperationalError

    from test_cases import upload

    app, jobs, fake, worker = setup_dialogue(settings)
    marker = "legacy synthetic result"
    fake.return_value = AnalysisReply(json.dumps({"body": marker}), 31, 7, 38)
    with browser(app) as lead:
        register(lead, "lead")
        path = create(lead)
        require(upload(lead, path, "before.txt", b"v17 material bytes"), 201)
        url = messages(path, spaces(lead, path)["team"])
        source = require(send(lead, url, "before", "Original question"), 201)
        job = require(request(lead, url, source), 202)
        while run(worker):
            pass
        old_response = require(lead.get(state_url(url, job)))["response_id"]
        assert old_response is not None
        with jobs.database.transaction(write=True) as repo:
            conn = repo.connection
            original = conn.execute("SELECT id,original FROM case_versions").fetchall()
            conn.execute("DROP TRIGGER protected_archive_no_new_lead")
            conn.execute("DROP TRIGGER protected_archive_no_lead_change")
            drop_problem_merges(conn)
            drop_group_dialogue(conn)
            for table in (
                "project_outcomes",
                "guest_identities",
                "project_sealed_archives",
                "account_tombstones",
                "hako_actor_turns",
                "hako_queue_turns",
                "personal_data_transfers",
                "personal_data_exports",
                "defense_records",
                "mentor_questions",
                "hako_tool_profiles",
                "external_processing_requests",
                "external_processing_consents",
                "governance_commands",
                "governance_delegations",
                "governance_consents",
                "governance_ballots",
                "governance_proposals",
                "project_governance",
                "problem_recurrences",
                "discussion_dispute_materials",
                "discussion_dispute_settlements",
                "discussion_dispute_rounds",
                "discussion_dispute_requests",
                "discussion_dispute_reviews",
                "hako_diagnostic_attempts",
                "discussion_result_audience",
                "discussion_result_sources",
                "discussion_results",
                "discussion_excerpt_recipients",
                "discussion_excerpt_grants",
                "discussion_messages",
                "discussion_moderation",
                "discussion_commands",
                "discussion_ballots",
                "discussion_proposals",
                "discussion_periods",
                "discussions",
            ):
                conn.execute(f"DROP TABLE {table}")
            conn.execute("DROP TABLE chat_mini_actions")
            conn.execute("DROP TABLE chat_mini_questions")
            conn.execute("DROP TABLE chat_team_answer_basis")
            drop_scoped_usage(conn)
            conn.execute("PRAGMA user_version=17")

        with monkeypatch.context() as patch:
            patch.setattr(store, "TEAM_ANSWER_BASIS_SCHEMA", "INVALID DDL")
            with pytest.raises(OperationalError):
                jobs.database.initialize()
        with jobs.database.transaction() as repo:
            assert repo.connection.execute("PRAGMA user_version").fetchone() == (17,)
        jobs.database.initialize()
        jobs.database.initialize()
        with jobs.database.transaction() as repo:
            conn = repo.connection
            assert conn.execute("SELECT id,original FROM case_versions").fetchall() == original
            assert conn.execute(
                "SELECT body FROM chat_messages WHERE id=?", (old_response,)
            ).fetchone() == (marker,)
            assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
            assert conn.execute("PRAGMA quick_check").fetchone() == ("ok",)

        assert get_history(lead, url)["messages"] == [source]
        state = require(lead.get(state_url(url, job)))
        assert state["state"] == "stale" and state["response_id"] is None
        assert send(lead, url, "hidden-reply", reply_to=old_response).status_code == 404

        follow = require(send(lead, url, "follow", "New request"), 201)
        require(request(lead, url, follow, "follow"), 202)
        fake.return_value = REPLY
        assert run(worker)
        assert marker not in json.dumps(context(fake.await_args.args[0]))
