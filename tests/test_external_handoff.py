"""Synthetic local P01-P12. No production transport, credentials or sockets."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Barrier, Event

import pytest
from test_auth import browser, register
from test_conversations import get_history, messages, require, spaces
from test_external_processing import set_choice
from test_external_projection import admit, choices, grant, own_consent, permit, proof
from test_external_revocation import ask, published, revoked, synthetic
from test_hako import run
from test_hako_dialogue import setup_dialogue, state_url
from test_hako_dispatch import usage_rows
from test_memberships import create

from backend.ai.case_analysis import AnalysisReply
from backend.database.hako import daily_reserved_calls
from backend.services.errors import DomainError
from backend.services.hako_jobs import JobService


@contextmanager
def authorized(settings):
    app, jobs, reply, _ = setup_dialogue(settings)
    with browser(app) as lead:
        register(lead, "lead")
        path = create(lead)
        url = messages(path, spaces(lead, path)["private"])
        permit(lead, path)
        own_consent(lead, path)
        job = ask(lead, url, "request")
        grant(lead, path, job)
        yield jobs, lead, path, url, job, reply


def restart(jobs):
    return JobService(
        jobs.database, jobs.settings, jobs.clock, jobs.planning_clock, offline_dialogue=True
    )


def charged(jobs):
    with jobs.database.transaction() as repo:
        return daily_reserved_calls(repo.connection, jobs.clock())


@pytest.mark.parametrize("event", ["withdraw", "regrant", "cancel", "lease"])
def test_p03_change_after_local_authorization_before_handoff(settings, monkeypatch, event):
    with authorized(settings) as (jobs, lead, path, url, job, reply):
        begin = jobs.begin_handoff
        invoked = []

        def intercept(call, data):
            assert jobs.handoff_current(data)
            invoked.append(call)
            if event == "cancel":
                require(lead.post(state_url(url, job) + "/cancel"))
            elif event == "lease":
                jobs.clock.move(jobs.lease_seconds + 1)
            else:
                set_choice(lead, choices(path, job), "withdraw", version=1, allow=False)
                if event == "regrant":
                    grant(lead, path, job, key="new", expected=2)
            assert not jobs.handoff_current(data)
            return begin(call, data)

        monkeypatch.setattr(jobs, "begin_handoff", intercept)
        assert run(synthetic(jobs, reply))
        assert len(invoked) == 1
        reply.assert_not_awaited()
        assert usage_rows(jobs) == [("generate", "not_sent", None, 1)]
        assert charged(jobs) == 0
        assert len(get_history(lead, url)["messages"]) == 1
        assert not run(synthetic(restart(jobs), reply))


@pytest.mark.parametrize("revoke_first", [False, True])
def test_p12_two_workers_cannot_consume_the_same_final_permit(settings, revoke_first):
    with authorized(settings) as (jobs, lead, path, url, job, reply):
        claimed = jobs.claim(dialogue=True)
        data = jobs.context(*claimed, external=True)
        call, admitted = admit(jobs, claimed, data)
        assert admitted
        gate, first = Barrier(3), Event()

        def dispatch(worker):
            gate.wait(timeout=5)
            if revoke_first:
                assert first.wait(5)
            result = worker.begin_handoff(call, data)
            if result:
                first.set()
            return result

        def revoke():
            gate.wait(timeout=5)
            if not revoke_first:
                assert first.wait(5)
            result = set_choice(lead, choices(path, job), "withdraw", version=1, allow=False)
            first.set()
            return result["status"]

        with ThreadPoolExecutor(max_workers=3) as pool:
            outcomes = [pool.submit(dispatch, worker) for worker in (jobs, restart(jobs))]
            assert pool.submit(revoke).result(timeout=10) == "refused"
            assert sum(o.result(timeout=10) for o in outcomes) == int(not revoke_first)
        assert not jobs.begin_handoff(call, data)
        assert not jobs.handoff_current(data)
        assert charged(jobs) == int(not revoke_first)
        if not revoke_first:
            jobs.usage(call, None, "unknown")
        assert not jobs.complete(*claimed, prepared=data, result={"body": "Too late"})
        revoked(lead, url, job)
        reply.assert_not_awaited()


@pytest.mark.parametrize("cancel_request", [False, True])
def test_p06_inflight_cancellation_is_charged_and_never_resurrected(settings, cancel_request):
    with authorized(settings) as (jobs, lead, path, url, job, reply):
        cancelled = Event()

        async def running(_prompt):
            if cancel_request:
                require(await asyncio.to_thread(lead.post, state_url(url, job) + "/cancel"))
            else:
                await asyncio.to_thread(
                    set_choice, lead, choices(path, job), "withdraw", version=1, allow=False
                )
            try:
                await asyncio.sleep(3)
            except asyncio.CancelledError:
                cancelled.set()
                return AnalysisReply('{"body":"Delayed reply that must be ignored"}')
            raise AssertionError("The live adapter call has not received a cancellation")

        reply.side_effect = running
        assert run(synthetic(jobs, reply))
        assert cancelled.is_set()
        assert usage_rows(jobs) == [("generate", "unknown", None, 1)]
        assert charged(jobs) == 1
        state = require(lead.get(state_url(url, job)))
        assert state["state"] == ("canceled" if cancel_request else "stale")
        assert state["response_id"] is None
        jobs.clock.move(jobs.lease_seconds + 1)
        assert not run(synthetic(restart(jobs), reply))
        assert reply.await_count == 1 and len(get_history(lead, url)["messages"]) == 1


@pytest.mark.parametrize("revoke", [True, False])
def test_restart_reclaims_only_unused_lease_and_rechecks_chosen_material(settings, revoke):
    with authorized(settings) as (jobs, lead, path, url, job, reply):
        original = jobs.claim(dialogue=True)
        prior = jobs.context(*original, external=True)
        assert proof(jobs, prior)
        if revoke:
            set_choice(lead, choices(path, job), "withdraw", version=1, allow=False)
        recovered = restart(jobs)
        jobs.clock.move(jobs.lease_seconds + 1)
        assert recovered.claim(dialogue=True) is None
        jobs.clock.move(5)
        fresh = recovered.claim(dialogue=True)
        assert fresh[0] == original[0] and fresh[1] != original[1]
        assert proof(jobs, prior) is None and not jobs.reserve(*original, False, prepared=prior)
        assert not jobs.complete(*original, result={"body": "Old lease"}, prepared=prior)
        asyncio.run(synthetic(recovered, reply).run(*fresh))
        if revoke:
            reply.assert_not_awaited()
            assert charged(jobs) == 0
            assert not require(lead.get(state_url(url, job)))["response_id"]
        else:
            assert reply.await_count == charged(jobs) == 1
            published(lead, url, job)


@pytest.mark.parametrize("outcome", ["rate_limit", "timeout", "never_returned", "no_counts"])
def test_p01_p04_p05_p09_provider_outcomes_survive_a_worker_restart(settings, outcome):
    with authorized(settings) as (jobs, lead, path, url, job, reply):
        if outcome == "rate_limit":
            reply.side_effect = DomainError("ai_rate_limited", "UNEXPOSED PROVIDER TEXT", 429)
        if outcome == "timeout":
            reply.side_effect = TimeoutError("UNEXPOSED PROVIDER TEXT")
        if outcome == "no_counts":
            reply.return_value = AnalysisReply('{"body":"Synthetic without usage"}')
        if outcome == "never_returned":
            claimed = jobs.claim(dialogue=True)
            data = jobs.context(*claimed, external=True)
            call, admitted = admit(jobs, claimed, data)
            assert admitted and jobs.begin_handoff(call, data)
        else:
            assert run(synthetic(jobs, reply))
        state = require(lead.get(state_url(url, job)))
        assert "UNEXPOSED" not in str(state)
        if outcome == "rate_limit":
            assert state["state"] == "queued"
            assert usage_rows(jobs)[0][1] == "ai_rate_limited"
            set_choice(lead, choices(path, job), "withdraw", version=1, allow=False)
        elif outcome == "timeout":
            assert state["state"] == "failed"
            assert usage_rows(jobs)[0][1] == "unknown"
        elif outcome == "no_counts":
            published(lead, url, job)
            with jobs.database.transaction() as repo:
                assert repo.connection.execute(
                    "SELECT prompt_tokens,completion_tokens,total_tokens FROM ai_usage"
                ).fetchall() == [(None, None, None)]
        recovered = restart(jobs)
        jobs.clock.move(jobs.lease_seconds + 10)
        assert not run(synthetic(recovered, reply))
        assert reply.await_count == int(outcome != "never_returned")
        assert charged(jobs) == 1
        if outcome == "never_returned":
            assert require(lead.get(state_url(url, job)))["state"] == "failed"
            assert usage_rows(jobs) == [("generate", "unknown", None, 1)]
            assert not recovered.begin_handoff(call, data)
            assert not recovered.complete(*claimed, prepared=data, result={"body": "Late"})


def test_p07_old_grant_cannot_be_substituted_on_repair(settings):
    with authorized(settings) as (jobs, lead, path, url, job, reply):

        async def invalid(_prompt):
            set_choice(lead, choices(path, job), "withdraw", version=1, allow=False)
            grant(lead, path, job, key="replacement", expected=2)
            return AnalysisReply("not valid JSON")

        reply.side_effect = invalid
        assert run(synthetic(jobs, reply))
        assert reply.await_count == charged(jobs) == 1
        assert usage_rows(jobs) == [
            ("generate", "invalid_json", None, 1),
            ("repair", "not_sent", None, 1),
        ]
        assert len(get_history(lead, url)["messages"]) == 1
        revoked(lead, url, job)


@pytest.mark.parametrize(
    "operation",
    [
        "role_suggestion",
        "concept_generation",
        "role_refinement",
        "plan_generation",
        "result_review",
    ],
)
@pytest.mark.parametrize("stage", ["prepare", "dispatch", "transport", "repair", "publication"])
def test_scoped_work_operation_withdrawal_survives_regrant(settings, operation, stage):
    from test_external_projection import structured
    from test_planning import enabled

    app, _ = enabled(settings)
    jobs = app.state.hako_jobs
    with browser(app) as lead, browser(app) as reviewer:
        register(lead, "lead")
        path, job = structured(lead, reviewer, operation)
        permit(lead, path, operation)
        own_consent(lead, path, operation)
        grant(lead, path, job)
        claimed = jobs.claim()
        assert claimed[0] == job["id"]

        def withdraw():
            set_choice(lead, choices(path, job), "withdraw", version=1, allow=False)

        if stage == "prepare":
            withdraw()
        prepared = jobs.context(*claimed, external=True)
        if stage == "prepare":
            assert not proof(jobs, prepared)
            assert not admit(jobs, claimed, prepared, hook=lambda *_: True)[1]
            assert charged(jobs) == 0
            return
        original = proof(jobs, prepared)
        assert original and original.operation == operation
        if stage == "dispatch":
            withdraw()
            grant(lead, path, job, key="reapprove", expected=2)
            assert proof(jobs, prepared) != original
            assert not admit(jobs, claimed, prepared, hook=lambda *_: True)[1]
            assert charged(jobs) == 0
            return
        call, admitted = admit(jobs, claimed, prepared)
        assert admitted
        if stage != "transport":
            assert jobs.begin_handoff(call, prepared)
            jobs.usage(call, None, "invalid_json" if stage == "repair" else "received")
        withdraw()
        grant(lead, path, job, key="reapprove", expected=2)
        assert not jobs.handoff_current(prepared)
        if stage == "transport":
            assert not jobs.begin_handoff(call, prepared)
            assert charged(jobs) == 0
        elif stage == "repair":
            assert not admit(jobs, claimed, prepared, repair=True, hook=lambda *_: True)[1]
            assert usage_rows(jobs)[-1][:2] == ("repair", "not_sent")
        else:
            assert not jobs.complete(*claimed, prepared=prepared, result={"body": "Too late"})
        assert not any(p["job_id"] == job["id"] for p in require(lead.get(path + "/proposals")))
        assert not restart(jobs).claim()


def test_projection_alone_is_not_an_authorization_to_publish(settings):
    with authorized(settings) as (jobs, lead, path, url, job, reply):
        claimed = jobs.claim(dialogue=True)
        data = jobs.context(*claimed, external=True)
        assert proof(jobs, data)
        assert not jobs.complete(*claimed, prepared=data, result={"body": "Unproven content"})
        revoked(lead, url, job)
        assert len(get_history(lead, url)["messages"]) == 1
        assert charged(jobs) == 0
