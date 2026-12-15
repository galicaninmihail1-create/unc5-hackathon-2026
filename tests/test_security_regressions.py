"""Independent security regression suite for BE-009.2D (A04)."""

from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event

from test_auth import browser, register
from test_conversations import messages, require, send, spaces
from test_hako import run
from test_hako_dialogue import context, request, setup_dialogue, state_url
from test_lobby import joined
from test_memberships import create
from test_sync import feed, snapshot

from backend.services import hako_worker


def test_acl_history_admissions_and_cursor_tampering(settings) -> None:
    app, _jobs, _fake, _worker = setup_dialogue(settings)
    with (
        browser(app) as lead,
        browser(app) as member,
        browser(app) as mentor,
        browser(app) as outsider,
    ):
        register(lead, "lead")
        register(member, "member")
        register(mentor, "mentor")
        register(outsider, "outsider")

        project = create(lead)
        lead_spaces = spaces(lead, project)
        team_url = messages(project, lead_spaces["team"])
        lead_private_url = messages(project, lead_spaces["private"])

        require(send(lead, team_url, "pre-1", "Pre-admission secret"), 201)
        require(send(lead, lead_private_url, "priv-1", "Lead private note"), 201)

        joined(lead, member, project)
        joined(lead, mentor, project, "mentor")

        # Outsider is rejected on threads, history, memory and sync feed
        assert outsider.get(project + "/threads").status_code in (403, 404)
        assert outsider.get(team_url).status_code in (403, 404)
        assert outsider.get(project + "/memory").status_code in (403, 404)
        assert outsider.get(project + "/events").status_code in (403, 404)

        # Mentor cannot access team/private chat or personal memory
        assert mentor.get(team_url).status_code in (403, 404)
        assert mentor.get(lead_private_url).status_code in (403, 404)
        assert mentor.get(project + "/memory").status_code in (403, 404)

        # Member cannot read lead's private thread or messages posted before admission
        assert member.get(lead_private_url).status_code in (403, 404)
        member_team_hist = require(member.get(team_url))
        bodies = [m["body"] for m in member_team_hist["messages"]]
        assert "Pre-admission secret" not in bodies

        # Malformed / forged cursor is rejected on chat history and safely handled on sync feed
        for bad_cursor in ("invalid-cursor", "999999999:deadbeef", "../etc/passwd"):
            assert member.get(team_url, params={"cursor": bad_cursor}).status_code in (
                400,
                409,
                422,
            )
            ev_resp = member.get(project + "/events", params={"after": bad_cursor})
            if ev_resp.status_code == 200:
                body = ev_resp.json()
                assert (
                    body.get("reset") is True
                    or body.get("resync_required") is True
                    or body.get("events") == []
                )
            else:
                assert ev_resp.status_code in (400, 409, 422)

        # Cross-project cursor cannot leak events from another project
        other_project = create(outsider, "Other")
        other_snap = snapshot(outsider, other_project)
        cross_resp = member.get(project + "/events", params={"cursor": other_snap["cursor"]})
        if cross_resp.status_code == 200:
            assert cross_resp.json()["events"] == []
        else:
            assert cross_resp.status_code in (400, 403, 404, 422)


def test_no_source_derived_leaks_and_memory_no_store(settings) -> None:
    app, _jobs, fake, worker = setup_dialogue(settings)
    with browser(app) as lead, browser(app) as member:
        register(lead, "lead")
        register(member, "member")
        project = create(lead)
        joined(lead, member, project)

        lead_priv = messages(project, spaces(lead, project)["private"])
        member_spaces = spaces(member, project)
        member_priv = messages(project, member_spaces["private"])
        team_url = messages(project, member_spaces["team"])

        require(send(lead, lead_priv, "lp1", "LEAD_PRIVATE_CANARY_42"), 201)
        require(send(member, member_priv, "mp1", "MEMBER_PRIVATE_CANARY_99"), 201)
        src = require(send(member, team_url, "tm1", "Team scope question"), 201)

        require(request(member, team_url, src, "team-ans"), 202)
        assert run(worker) and fake.await_count == 1
        prompt = fake.await_args.args[0]
        raw_prompt = prompt.system + "\n" + prompt.user
        assert "LEAD_PRIVATE_CANARY_42" not in raw_prompt
        assert "MEMBER_PRIVATE_CANARY_99" not in raw_prompt
        assert context(prompt)["request"] == "Team scope question"

        # Personal memory endpoint must prohibit caching
        mem_resp = member.get(project + "/memory")
        assert mem_resp.status_code == 200
        assert "no-store" in mem_resp.headers.get("cache-control", "").lower()


def test_no_budget_disclosure_on_shared_quota_exhaustion(settings) -> None:
    app, _jobs, fake, worker = setup_dialogue(settings, hako_daily_requests=1)
    with browser(app) as lead, browser(app) as member:
        register(lead, "lead")
        register(member, "member")
        project = create(lead)
        joined(lead, member, project)

        lead_priv = messages(project, spaces(lead, project)["private"])
        member_priv = messages(project, spaces(member, project)["private"])

        m1 = require(send(lead, lead_priv, "q1", "First quota consumer"), 201)
        require(request(lead, lead_priv, m1, "a1"), 202)
        assert run(worker) and fake.await_count == 1

        m2 = require(send(member, member_priv, "q2", "Second request over daily quota"), 201)
        job2 = require(request(member, member_priv, m2, "a2"), 202)
        assert run(worker)
        assert fake.await_count == 1

        state = require(member.get(state_url(member_priv, job2)))
        assert state["state"] == "failed"
        assert state["error_code"] == "ai_unavailable"
        serialized = str(state).lower()
        assert "quota" not in serialized and "limit" not in serialized and "daily" not in serialized


def test_f01_prepare_prompt_runs_before_reserve_and_dispatch(settings, monkeypatch) -> None:
    """Re-verify F-01 on BE-009.2D: oversized prompt fails before reserve() and burns 0 quota."""
    app, jobs, fake, worker = setup_dialogue(settings, hako_daily_requests=1)
    reserve_calls = 0
    orig_reserve = jobs.reserve

    def spy_reserve(*args, **kwargs):
        nonlocal reserve_calls
        reserve_calls += 1
        return orig_reserve(*args, **kwargs)

    monkeypatch.setattr(jobs, "reserve", spy_reserve)
    monkeypatch.setattr(hako_worker, "MAX_CONTEXT", 10)

    with browser(app) as lead:
        register(lead, "lead")
        project = create(lead)
        priv = messages(project, spaces(lead, project)["private"])
        msg = require(send(lead, priv, "big1", "Question exceeding artificial context budget"), 201)
        job = require(request(lead, priv, msg, "f01-key"), 202)

        assert run(worker)
        assert reserve_calls == 0
        assert fake.await_count == 0

        state = require(lead.get(state_url(priv, job)))
        assert state["state"] == "failed"
        assert state["error_code"] == "ai_context_unavailable"

        conn = sqlite3.connect(settings.database_path)
        try:
            usage_rows = conn.execute("SELECT count(*) FROM ai_usage").fetchone()[0]
        finally:
            conn.close()
        assert usage_rows == 0


def test_duplicate_send_and_revoke_race_prevent_double_or_post_leave_dispatch(
    settings, monkeypatch
) -> None:
    app, jobs, fake, worker = setup_dialogue(settings)

    with browser(app) as lead, browser(app) as member:
        register(lead, "lead")
        register(member, "member")
        project = create(lead)
        joined(lead, member, project)

        priv = messages(project, spaces(member, project)["private"])
        m1 = require(send(member, priv, "dup-msg", "Check idempotent concurrent send"), 201)

        # Concurrent duplicate send with identical Idempotency-Key creates only one job
        barrier = Barrier(2)

        def call_same_key() -> tuple[int, str]:
            barrier.wait(5)
            resp = request(member, priv, m1, "same-key-1")
            return resp.status_code, resp.json().get("id", "")

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(call_same_key)
            f2 = pool.submit(call_same_key)
            r1, r2 = f1.result(10), f2.result(10)

        assert r1[0] == 202 and r2[0] == 202
        assert r1[1] and r1[1] == r2[1]
        # Distinct Idempotency-Key for the same source message is rejected with 409
        assert request(member, priv, m1, "different-key-2").status_code == 409
        assert run(worker) and fake.await_count == 1

        # Revocation race: member leaves while worker pauses right before authorize_dispatch
        reached, release = Event(), Event()
        orig_auth = jobs.authorize_dispatch

        def paused_authorize(*args, **kwargs):
            reached.set()
            assert release.wait(5)
            return orig_auth(*args, **kwargs)

        monkeypatch.setattr(jobs, "authorize_dispatch", paused_authorize)
        m2 = require(send(member, priv, "rev-msg", "Message before leave"), 201)
        require(request(member, priv, m2, "rev-key"), 202)

        with ThreadPoolExecutor(max_workers=1) as pool:
            work = pool.submit(run, worker)
            try:
                assert reached.wait(5)
                assert member.post(project + "/leave").status_code in (200, 204)
            finally:
                release.set()
            work.result(10)

        # Provider must not have been dispatched for the revoked member
        assert fake.await_count == 1
        assert feed(lead, project, snapshot(lead, project)["cursor"])["events"] == []


def test_r03_moderation_hold_blocks_closure_and_outsider_metadata_access(settings) -> None:
    """Verify R-03 moderation hold blocks closure and hides dispute metadata from outsiders."""
    from test_discussion_dialogue import group_for
    from test_hako_discussions_http import write

    app, _jobs, _fake, _worker = setup_dialogue(settings)
    with browser(app) as lead, browser(app) as member, browser(app) as outsider:
        register(lead, "hold_lead")
        register(member, "hold_member")
        register(outsider, "hold_outsider")
        path, group = group_for(lead, member)
        joined(lead, outsider, path)
        lead_view = require(lead.get(group), 200)
        require(
            write(
                lead,
                group + "/close-proposals",
                "hold-close",
                expected_roster_version=lead_view["version"],
            ),
            201,
        )
        member_id = next(
            row["id"]
            for row in require(lead.get(path + "/members"), 200)
            if row["role"] == "member"
        )
        member_period = require(member.get(group), 200)["admission_id"]
        assert (
            write(
                lead,
                group + "/removals",
                "hold-remove",
                basis="safety",
                expected_period=member_period,
                target_id=member_id,
                reason="Verified safety hold check",
            ).status_code
            == 204
        )
        held_view = require(lead.get(group), 200)
        assert held_view["hold"] is True
        assert (
            write(
                lead,
                group + "/close-proposals",
                "blocked-close",
                expected_roster_version=held_view["version"],
            ).status_code
            == 409
        )
        assert outsider.get(group).status_code == 404
        assert require(outsider.get(path + "/discussion-disputes"), 200) == []
