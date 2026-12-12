"""Private memory acceptance through the HTTP API, worker and persistent SQLite."""

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event

import pytest
from test_auth import browser, register
from test_cases import upload
from test_conversations import get_history, messages, require, send, spaces
from test_hako import run
from test_hako_dialogue import context, request, setup_dialogue, state_url
from test_lobby import joined
from test_memberships import create
from test_sync import feed, snapshot

from backend.ai.case_analysis import AnalysisReply
from backend.database import store
from backend.main import create_app
from backend.services import sync_publish

QUOTE = "I prefer Python"
CORRECTION = "I prefer Python with type hints"


def answer(quote=None, *, source="current_message", category="preference"):
    payload = {"body": "Synthetic answer"}
    if quote:
        payload["memory"] = {"quote": quote, "category": category, "source": source}
    return AnalysisReply(json.dumps(payload), 13, 7, 20)


def listing(client, project):
    response = client.get(project + "/memory")
    assert response.headers["Cache-Control"] == "no-store"
    return require(response)


def decide(client, project, item, action, key, *, body=None):
    data = {
        "action": action,
        "version": item["version"],
        "expected_state_version": item["state_version"],
    }
    if body is not None:
        data["body"] = body
    return client.post(
        f"{project}/memory/{item['id']}/decisions", json=data, headers={"Idempotency-Key": key}
    )


def start(client, url, key, body):
    source = require(send(client, url, key, body), 201)
    return source, require(request(client, url, source, key), 202)


def propose(client, project, url, fake, worker, *, key="first", quote=QUOTE):
    fake.return_value = answer(quote)
    source, job = start(client, url, key, quote)
    assert run(worker)
    assert require(client.get(state_url(url, job)))["state"] == "succeeded"
    item, *others = listing(client, project)
    assert (item["state"], item["kind"]) == ("pending", "claim")
    assert item["source_id"] == source["id"]
    assert item["source_author_id"] == source["author_id"]
    fake.return_value = answer()
    return item, source


def test_private_memory_e2e_persists_and_only_uses_relevant_consented_facts(settings):
    app, jobs, fake, worker = setup_dialogue(settings)
    with browser(app) as lead, browser(app) as member, browser(app) as mentor:
        register(lead, "lead")
        register(member, "member")
        register(mentor, "mentor")
        path = create(lead)
        joined(lead, member, path)
        joined(lead, mentor, path, "mentor")
        threads = spaces(member, path)
        private, team = messages(path, threads["private"]), messages(path, threads["team"])
        before = snapshot(lead, path)
        item, source = propose(member, path, private, fake, worker)
        assert fake.await_count == 1
        assert context(fake.await_args.args[0])["memory"] == []
        assert listing(lead, path) == []
        assert mentor.get(path + "/memory").status_code == 403
        assert lead.get(f"{path}/memory/{item['id']}/revisions").status_code == 404
        assert decide(lead, path, item, "accept", "alien").status_code == 404
        assert decide(mentor, path, item, "accept", "alien").status_code == 403
        other = create(member, "Independent project")
        assert listing(member, other) == []
        assert decide(member, other, item, "accept", "foreign").status_code == 404
        start(member, private, "pending", "Python alternatives?")
        assert run(worker)
        assert context(fake.await_args.args[0])["memory"] == []

        before_consent = snapshot(member, path)
        consent = require(decide(member, path, item, "accept", "consent"))
        assert (consent["state"], consent["kind"], consent["version"]) == ("consented", "claim", 1)
        assert require(decide(member, path, item, "accept", "consent")) == consent
        assert decide(member, path, item, "refuse", "consent").status_code == 409
        events = feed(member, path, before_consent["cursor"])["events"]
        assert [(e["kind"], e["visibility"], e["areas"]) for e in events] == [
            ("memory_changed", "personal", ["memory"])
        ]
        for value in (QUOTE, item["id"], source["id"], item["source_author_id"]):
            assert value not in json.dumps(events)
        assert feed(lead, path, before["cursor"])["events"] == []
        after = snapshot(lead, path)
        assert all(after[k] == v for k, v in before.items() if k != "server_time")
        assert member.get(path + "/jobs").json() == []

        start(member, private, "relevant", "Python patterns?")
        assert run(worker)
        relevant = fake.await_args.args[0]
        assert context(relevant)["memory"] == [
            {"category": "preference", "kind": "claim", "body": QUOTE}
        ]
        assert QUOTE not in relevant.system
        start(member, private, "unrelated", "Explain ceramics")
        assert run(worker)
        assert context(fake.await_args.args[0])["memory"] == []
        fake.return_value = answer(QUOTE)
        start(member, team, "team", QUOTE)
        assert run(worker) and not run(worker)
        assert "memory" not in context(fake.await_args.args[0])
        assert listing(member, path) == [consent]
        assert fake.await_count == 5
        cookies = dict(member.cookies)
    with browser(create_app(jobs.settings), cookies=cookies) as reopened:
        assert listing(reopened, path) == [consent]
    with jobs.database.transaction() as repo:
        usage = repo.connection.execute("SELECT COUNT(*) FROM ai_usage").fetchone()
        assert usage == (5,)
        stored = [
            json.loads(row[0]) for row in repo.connection.execute("SELECT input FROM ai_jobs")
        ]
        assert sum(entry["memory_refs"] == [[item["id"], 1]] for entry in stored) == 1
        assert QUOTE not in json.dumps(stored)


def test_refuse_defer_correct_and_withdraw_are_version_bound(settings):
    app, _, fake, worker = setup_dialogue(settings)
    with browser(app) as lead:
        register(lead, "lead")
        path = create(lead)
        url = messages(path, spaces(lead, path)["private"])
        item, _ = propose(lead, path, url, fake, worker)
        deferred = require(decide(lead, path, item, "defer", "later"))
        assert deferred["state"] == "deferred"
        assert decide(lead, path, item, "accept", "stale").status_code == 409
        refused = require(decide(lead, path, deferred, "refuse", "no"))
        assert refused["state"] == "refused"
        fake.return_value = answer("I PREFER PYTHON.")
        start(lead, url, "duplicate", "I PREFER PYTHON.")
        assert run(worker)
        assert listing(lead, path) == [refused]
        fake.return_value = answer("I usually prefer Python")
        start(lead, url, "near-duplicate", "I usually prefer Python")
        assert run(worker)
        assert listing(lead, path) == [refused]
        correct = require(decide(lead, path, refused, "correct", "edit", body=CORRECTION))
        assert (correct["id"], correct["version"], correct["state"], correct["origin"]) == (
            item["id"],
            2,
            "pending",
            "owner_correction",
        )
        assert decide(lead, path, refused, "accept", "stale-v").status_code == 409
        active = require(decide(lead, path, correct, "accept", "yes"))
        assert active["state"] == "consented"
        fake.return_value = answer()
        start(lead, url, "revised", "Python type hints?")
        assert run(worker)
        assert [item["body"] for item in context(fake.await_args.args[0])["memory"]] == [CORRECTION]
        retired = require(decide(lead, path, active, "revoke", "withdraw"))
        assert retired["state"] == "deleted" and retired["historical"]
        versions = require(lead.get(f"{path}/memory/{item['id']}/revisions"))
        assert [(v["version"], v["state"], v["kind"], v["historical"]) for v in versions] == [
            (2, "deleted", "claim", True),
            (1, "superseded", "claim", True),
        ]
        fake.return_value = answer()
        start(lead, url, "after", "Python questions")
        assert run(worker)
        projected = context(fake.await_args.args[0])
        assert projected["memory"] == []
        assert CORRECTION not in json.dumps(projected)


@pytest.mark.parametrize(
    ("body", "candidate", "calls"),
    [
        (QUOTE, answer("I prefer Rust"), 1),
        (QUOTE, answer(QUOTE, source="made-up-message"), 2),
        ("I temporarily prefer Python today", answer("I temporarily prefer Python today"), 1),
        ("I prefer Python. [конфиденциально]", answer(QUOTE), 1),
        ("I prefer [конфиденциально]", answer("I prefer [конфиденциально]"), 1),
        ("Actually I prefer Python only for this task", answer(QUOTE), 1),
        ("I prefer Python for this task", answer("I prefer Python for this task"), 1),
        (QUOTE + "?", answer(QUOTE), 1),
        ("I finished the work", answer("I finished the work", category="skill_claim"), 1),
        (
            "My colleague knows Python",
            answer("My colleague knows Python", category="skill_claim"),
            1,
        ),
        (QUOTE, answer(QUOTE, category="skill_claim"), 1),
        (
            QUOTE,
            AnalysisReply(
                json.dumps(
                    {
                        "body": "answer",
                        "memory": {
                            "source": "current_message",
                            "quote": QUOTE,
                            "category": "preference",
                            "consent": True,
                        },
                    }
                ),
                1,
                1,
                2,
            ),
            2,
        ),
    ],
)
def test_ineligible_provenance_temporary_and_restricted_candidates(
    settings, body, candidate, calls
):
    app, _, fake, worker = setup_dialogue(settings)
    fake.side_effect = [candidate, answer()]
    with browser(app) as lead:
        register(lead, "lead")
        path = create(lead)
        url = messages(path, spaces(lead, path)["private"])
        _, job = start(lead, url, "no-memory", body)
        assert run(worker)
        assert require(lead.get(state_url(url, job)))["state"] == "succeeded"
        assert listing(lead, path) == []
        assert fake.await_count == calls


@pytest.mark.parametrize("stage", ["dispatch", "publication"])
@pytest.mark.parametrize("action", ["revoke", "correct"])
def test_memory_change_invalidates_dispatch_and_publication(settings, monkeypatch, stage, action):
    app, jobs, fake, worker = setup_dialogue(settings)
    ready, changed = Event(), Event()
    authorize = jobs.authorize_dispatch
    complete = jobs.complete

    def before_dispatch(*args, **kwargs):
        ready.set()
        assert changed.wait(5)
        return authorize(*args, **kwargs)

    def before_publication(*args, **kwargs):
        ready.set()
        assert changed.wait(5)
        return complete(*args, **kwargs)

    with browser(app) as lead, ThreadPoolExecutor(max_workers=1) as pool:
        register(lead, "lead")
        path = create(lead)
        url = messages(path, spaces(lead, path)["private"])
        item, _ = propose(lead, path, url, fake, worker)
        active = require(decide(lead, path, item, "accept", "consent"))

        # Persist an answer based on memory so a later prompt can prove it is suppressed.
        fake.return_value = AnalysisReply(
            '{"body":"I prefer Python in a generated reply"}', 1, 1, 2
        )
        _, basis_job = start(lead, url, "basis", "Python reminders?")
        assert run(worker)
        assert require(lead.get(state_url(url, basis_job)))["response_id"]
        fake.return_value = AnalysisReply('{"body":"I prefer Python via chat history"}', 1, 1, 2)
        _, inherited_job = start(lead, url, "indirect", "Could you recap the last answer?")
        assert run(worker)
        inherited_reply = require(lead.get(state_url(url, inherited_job)))["response_id"]
        link = require(
            send(lead, url, "link", "Persist a link to the answer.", reply_to=inherited_reply), 201
        )
        intermediate = context(fake.await_args.args[0])
        assert intermediate["memory"] == []
        assert QUOTE in json.dumps(intermediate["history"])
        fake.return_value = answer()
        _, pending = start(lead, url, "race", "Python application?")
        before = snapshot(lead, path)
        if stage == "dispatch":
            monkeypatch.setattr(jobs, "authorize_dispatch", before_dispatch)
        else:
            monkeypatch.setattr(jobs, "complete", before_publication)
        task = pool.submit(run, worker)
        try:
            assert ready.wait(5)
            require(
                decide(
                    lead,
                    path,
                    active,
                    action,
                    "changed",
                    body=CORRECTION if action == "correct" else None,
                )
            )
        finally:
            changed.set()
        assert task.result(timeout=5)
        assert fake.await_count == (3 if stage == "dispatch" else 4)
        terminal = require(lead.get(state_url(url, pending)))
        assert (terminal["state"], terminal["response_id"]) == ("stale", None)
        with jobs.database.transaction() as repo:
            usage = repo.connection.execute(
                "SELECT outcome FROM ai_usage WHERE job_id=?", (pending["id"],)
            ).fetchone()
            assert usage == ("not_sent" if stage == "dispatch" else "received",)
        assert [e["kind"] for e in feed(lead, path, before["cursor"])["events"]] == [
            "memory_changed"
        ]
        start(lead, url, "after", "Python follow-up?")
        assert run(worker)
        data = context(fake.await_args.args[0])
        assert data["memory"] == []
        assert QUOTE not in json.dumps(data)
        history = get_history(lead, url)["messages"]
        assert history
        assert "via chat history" not in json.dumps(history)
        assert "in a generated reply" not in json.dumps(history)
        assert next(row for row in history if row["id"] == link["id"])["reply_to"] is None
        for derived in (basis_job, inherited_job):
            status = require(lead.get(state_url(url, derived)))
            assert (status["state"], status["response_id"]) == ("stale", None)


def test_concurrent_accept_and_exclude_use_compare_and_swap(settings):
    app, _, fake, worker = setup_dialogue(settings)
    with browser(app) as lead, ThreadPoolExecutor(max_workers=2) as pool:
        register(lead, "lead")
        path = create(lead)
        url = messages(path, spaces(lead, path)["private"])
        item, _ = propose(lead, path, url, fake, worker)
        barrier = Barrier(2)

        def compete(action):
            barrier.wait(timeout=5)
            return decide(lead, path, item, action, action)

        accepted, excluded = [pool.submit(compete, a) for a in ("accept", "exclude")]
        assert sorted(f.result(timeout=5).status_code for f in (accepted, excluded)) == [200, 409]
        (current,) = listing(lead, path)
        if current["state"] == "consented":
            current = require(decide(lead, path, current, "exclude", "exclude-after"))
        assert current["state"] == "deleted"


def test_consent_and_event_rollback_together(settings, monkeypatch):
    app, _, fake, worker = setup_dialogue(settings)
    publish = sync_publish.publish

    def stop_after_event(*args, **kwargs):
        publish(*args, **kwargs)
        raise RuntimeError("Injected event failure")

    with browser(app) as lead:
        register(lead, "lead")
        path = create(lead)
        url = messages(path, spaces(lead, path)["private"])
        item, _ = propose(lead, path, url, fake, worker)
        before = snapshot(lead, path)
        with monkeypatch.context() as patch:
            patch.setattr(sync_publish, "publish", stop_after_event)
            with pytest.raises(RuntimeError, match="Injected event failure"):
                decide(lead, path, item, "accept", "retryable")
        assert listing(lead, path) == [item]
        assert feed(lead, path, before["cursor"])["events"] == []
        assert require(decide(lead, path, item, "accept", "retryable"))["state"] == "consented"


def test_restore_v16_and_dont_create_memory_from_existing_messages(settings, monkeypatch):
    app, jobs, _, _ = setup_dialogue(settings)
    with monkeypatch.context() as patch:
        patch.setattr(store, "SCHEMA_VERSION", 16)
        patch.setattr(store, "migrate_memory", lambda conn: None)
        with browser(app) as lead:
            register(lead, "lead")
            path = create(lead)
            case = upload(lead, path, "case.txt", b"Existing synthetic case")
            assert case.status_code == 201
            url = messages(path, spaces(lead, path)["private"])
            require(send(lead, url, "existing", QUOTE), 201)
    db = jobs.database

    def baseline():
        with db.transaction() as repo:
            conn = repo.connection
            return (
                conn.execute("SELECT * FROM chat_messages").fetchall(),
                conn.execute("SELECT * FROM case_versions").fetchall(),
                conn.execute("SELECT * FROM sync_events ORDER BY ordinal").fetchall(),
            )

    rows = baseline()
    assert all(rows)
    assert any(isinstance(value, bytes) for value in rows[1][0])
    migrate = store.migrate_memory

    def interrupt(conn):
        migrate(conn)
        raise RuntimeError("Injected v17 migration failure")

    with monkeypatch.context() as patch:
        patch.setattr(store, "migrate_memory", interrupt)
        with pytest.raises(RuntimeError, match="Injected v17 migration failure"):
            db.initialize()
    with db.transaction() as repo:
        conn = repo.connection
        assert conn.execute("PRAGMA user_version").fetchone() == (16,)
        assert not conn.execute(
            "SELECT name FROM sqlite_master WHERE name LIKE 'hako_memory_%'"
        ).fetchall()
    assert baseline() == rows
    db.initialize()
    db.initialize()
    assert baseline() == rows
    with db.transaction() as repo:
        conn = repo.connection
        assert conn.execute("PRAGMA user_version").fetchone() == (28,)
        assert conn.execute("PRAGMA quick_check").fetchone() == ("ok",)
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("SELECT COUNT(*) FROM hako_memory_revisions").fetchone() == (0,)


def test_old_prompt_versions_are_stale_and_completed_responses_are_retained(settings):
    app, jobs, fake, worker = setup_dialogue(settings)
    with browser(app) as lead:
        register(lead, "lead")
        path = create(lead)
        url = messages(path, spaces(lead, path)["private"])
        _, complete = start(lead, url, "completed", "First dialogue")
        assert run(worker)
        _, pending = start(lead, url, "pending", "Old pending dialogue")
        with jobs.database.transaction(write=True) as repo:
            repo.connection.execute(
                """UPDATE ai_jobs SET input=json_set(input,
                   '$.prompt_versions.instruction','conversation-1',
                   '$.prompt_versions.result','conversation-1')
                   WHERE id IN (?,?)""",
                (complete["id"], pending["id"]),
            )
        assert not run(worker) and fake.await_count == 1
        assert require(lead.get(state_url(url, pending)))["state"] == "stale"
        assert require(lead.get(state_url(url, complete)))["state"] == "succeeded"
        assert sum(m["author_kind"] == "hako" for m in get_history(lead, url)["messages"]) == 1


def test_departure_revokes_access_and_readmission_preserves_own_record(settings):
    app, _, fake, worker = setup_dialogue(settings)
    with browser(app) as lead, browser(app) as member:
        register(lead, "lead")
        register(member, "member")
        path = create(lead)
        membership = joined(lead, member, path)
        url = messages(path, spaces(member, path)["private"])
        item, _ = propose(member, path, url, fake, worker)
        approved = require(decide(member, path, item, "accept", "consent"))
        assert member.post(path + "/leave").status_code == 204
        assert member.get(path + "/memory").status_code == 404
        assert decide(member, path, approved, "revoke", "withdraw").status_code == 404
        assert joined(lead, member, path)["id"] == membership["id"]
        assert listing(member, path) == [approved]
        start(member, url, "readmitted", "Python follow-up?")
        assert run(worker)
        assert context(fake.await_args.args[0])["memory"] == []
