"""An outcome ends work atomically. Archival additionally disables manual discussion."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from threading import Event

import pytest
from test_auth import browser, register
from test_conversations import messages, send, spaces
from test_defense_preparation import choose, tick
from test_execution import decision, materialize, route
from test_governance import offer
from test_hako import run
from test_hako_dialogue import REPLY, request, setup_dialogue, state_url
from test_hako_proactive import notices
from test_lobby import save_event
from test_planning import create_app
from test_shared_feedback import final
from test_verification import require
from test_work_support import cards, instant, problem, respond, team

from backend.services.sync_publish import SCHEDULED_ALERTS


def test_completion_ends_open_work_and_initiatives_before_scheduled_review_or_restart(settings):
    with ExitStack() as stack:
        app, path, (root, child), (lead, other, _) = team(stack, settings)
        project = path.split("/")[-1]
        choose(other, path)
        url = route(path, root)
        problem(lead, url, "integration_risk")
        (own,) = cards(lead, path)
        respond(lead, path, own, "request_specialist", until=instant())
        tick(app, settings)
        assert notices(other, project, {"work_help_request"})
        assert notices(lead, project, {"defense_review_due"})
        assert require(lead.get(path + "/mini-dialogues"), 200)
        before = require(lead.get(path + "/plan"), 200)
        assert final(lead, path)["status"] == "accepted"
        assert not notices(lead, project, SCHEDULED_ALERTS)
        assert not notices(other, project, SCHEDULED_ALERTS)
        assert not cards(other, path)
        assert not require(other.get(path + "/work-packages/offers"), 200)
        assert require(decision(lead, url, "defer", 2), 409)["error"]["code"] == "project_completed"
        assert save_event(lead, path, version=1, defense_at=None).status_code == 409
        assert before["tasks"] == require(other.get(path + "/plan"), 200)["tasks"]
        with app.state.auth.database.transaction() as repo:
            conn = repo.connection
            for clause in (
                "work_support WHERE closed_at IS NULL",
                "addressed_access",
                "work_review_schedule",
                "chat_mini_questions WHERE state IN ('pending','snoozed')",
                "discussion_proposals WHERE is_hako=1 AND state='pending'",
                "ai_jobs WHERE state IN ('queued','running')",
            ):
                assert not conn.execute("SELECT 1 FROM " + clause).fetchall(), clause
        cookies = lead.cookies
        archive = offer(
            lead,
            path + "/governance",
            "archive",
            "archive_project",
            {"expected_archive_version": 0},
        )
        assert archive["status"] == "accepted"
        assert choose(other, path, False, 1)["willing"] is False
        assert (
            other.put(
                path + "/defense/participation", json={"willing": True, "expected_version": 2}
            ).status_code
            == 409
        )
        chat = messages(path, spaces(other, path)["private"])
        assert send(other, chat, "archived").status_code == 409
    restarted = create_app(settings)
    with browser(restarted) as lead:
        lead.cookies.update(cookies)
        tick(restarted, settings)
        assert not notices(lead, project, SCHEDULED_ALERTS)
        status = require(lead.get(path + "/defense/epilogue"), 200)
        assert status["archived_at"] and status["unresolved_blocker_task_ids"]
        restore = path + "/defense/epilogue/restore"
        assert lead.post(restore, json={"expected_archive_version": 1}).status_code == 200
        assert lead.post(restore, json={"expected_archive_version": 1}).status_code == 200
        tick(restarted, settings)
        assert not notices(lead, project, SCHEDULED_ALERTS)
        assert (
            require(lead.get(path + "/defense/epilogue"), 200)["outcome_id"] == status["outcome_id"]
        )
        assert decision(lead, url, "defer", 2).status_code == 409
        assert (
            send(lead, messages(path, spaces(lead, path)["private"]), "restored").status_code == 201
        )


@pytest.mark.parametrize("when", ["before_dispatch", "before_publication"])
def test_finish_during_worker_stops_owned_job_and_does_not_create_new_answers(
    settings, monkeypatch, when
):
    app, jobs, fake, worker = setup_dialogue(settings)
    reached, release = Event(), Event()
    authorize = jobs.authorize_dispatch

    def pause(*args, **kwargs):
        reached.set()
        assert release.wait(10)
        return authorize(*args, **kwargs)

    async def hold_reply(_prompt):
        reached.set()
        assert await asyncio.to_thread(release.wait, 10)
        return REPLY

    if when == "before_dispatch":
        monkeypatch.setattr(jobs, "authorize_dispatch", pause)
    else:
        fake.side_effect = hold_reply
    with browser(app) as lead, browser(app) as other, ThreadPoolExecutor(max_workers=1) as pool:
        register(lead, "lead")
        register(other, "other")
        path, _, _ = materialize(lead, member=other)
        chat = messages(path, spaces(other, path)["private"])
        source = require(send(other, chat, "work", "Explain current limitations"), 201)
        first = require(request(other, chat, source), 202)
        next_source = require(send(other, chat, "work2", "What else needs a check?"), 201)
        second = require(request(other, chat, next_source, "next"), 202)
        work = pool.submit(run, worker)
        try:
            assert reached.wait(10)
            assert final(lead, path)["status"] == "accepted"
        finally:
            release.set()
        assert work.result(timeout=10)
        assert not run(worker)
        assert fake.await_count == (1 if when == "before_publication" else 0)
        for job in (first, second):
            assert require(other.get(state_url(chat, job)), 200)["state"] == "stale"
        assert "Synthetic Hako answer" not in other.get(chat).text
        with jobs.database.transaction() as repo:
            assert not repo.connection.execute(
                "SELECT 1 FROM chat_answer_jobs WHERE response_id IS NOT NULL"
            ).fetchone()
            assert repo.connection.execute("SELECT outcome FROM ai_usage").fetchall() == [
                ("received" if when == "before_publication" else "not_sent",)
            ]
