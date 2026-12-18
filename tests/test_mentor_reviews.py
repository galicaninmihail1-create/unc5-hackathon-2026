"""R-02. A scoped review grants no membership or human approval authority."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack

import pytest
from test_auth import browser, register
from test_execution import add, materialize, route
from test_governance import command
from test_hako import run
from test_hako_dialogue import context, setup_dialogue
from test_lobby import joined
from test_results import move, reviewer_plan, verdict
from test_shared_feedback import grant_team
from test_sync import cards, feed, snapshot
from test_verification import prepare, require
from test_work_state import board
from test_work_state import snapshot as work
from test_work_support import team

from backend.ai.case_analysis import AnalysisReply
from backend.services import hako_proactive
from backend.services.errors import DomainError


def test_team_overview_map_and_cursor_follow_only_the_accepted_grant(settings):
    with ExitStack() as stack:
        app, path, (root, child), (lead, other, mentor) = team(stack, settings, with_mentor=True)
        limited = snapshot(mentor, path)
        assert not cards(limited) and limited["work"]["progress"] is None
        grant = grant_team(lead, mentor, path)
        granted = snapshot(mentor, path)
        assert granted["work"]["scope"] == "team"
        assert set(cards(granted)) == {root["id"], child["id"]}
        assert granted["work"]["progress"] == snapshot(lead, path)["work"]["progress"]
        assert granted["requirements"]["total"] > 0
        assert not granted["access"]["can_manage_project"]
        assert not granted["access"]["can_publish_focus"]
        assert not granted["work"]["world"]["hako_activity"]
        assert not board(work(mentor, path, mine=True))
        assert not any(
            action["allowed"]
            for card in cards(granted).values()
            for action in card["actions"].values()
        )
        assert feed(mentor, path, limited["cursor"])["reason"] == "scope_changed"
        assert not feed(mentor, path, granted["cursor"])["resync_required"]
        assert (
            mentor.get(path + "/mentor/summary", params={"task_id": child["id"]}).status_code == 404
        )
        require(command(lead, grant + "/revoke", "withdraw", expected_version=2), 200)
        after = snapshot(mentor, path)
        assert after["work"]["scope"] == "assigned_reviews" and after["requirements"] is None
        assert not cards(after)
        assert feed(mentor, path, granted["cursor"])["reason"] == "scope_changed"
        assert (
            mentor.get(path + "/work-state", params={"focus_task_id": child["id"]}).status_code
            == 404
        )


def setup_review(stack, settings, *, assigned=False, critical=False):
    app, jobs, reply, worker = setup_dialogue(settings)
    lead, other, mentor = [stack.enter_context(browser(app)) for _ in range(3)]
    register(lead, "reviewlead").raise_for_status()
    register(other, "reviewmember").raise_for_status()
    reviewer = register(mentor, "limitedmentor").json()["id"]

    def configure(path, req, owner, plan):
        if assigned:
            reviewer_plan(lead, reviewer)(path, req, owner, plan)
        if critical:
            plan["tasks"][0]["priority"] = "critical"

    path, _, (root, child) = materialize(lead, member=other, mentor=mentor, change=configure)
    while run(worker):
        pass
    assert reply.await_count == 0
    return jobs, reply, worker, lead, other, mentor, path, root, child


def overview(person, path, task=None):
    query = {"task_id": task["id"]} if task else {}
    response = person.get(path + "/mentor/summary", params=query)
    assert response.headers["cache-control"] == "no-store"
    return require(response, 200)["overview"]


def ask(person, path, view, task=None, key="one"):
    return command(
        person,
        path + "/mentor/summary",
        key,
        expected_basis=view["basis"],
        task_id=task["id"] if task else None,
    )


def scan(jobs):
    hako_proactive.scan(jobs.database, jobs.settings, jobs=jobs)


def jobs_for_mentor(jobs):
    with jobs.database.transaction() as repo:
        return repo.connection.execute(
            """SELECT id,state FROM ai_jobs WHERE json_type(input,'$.mentor_overview')='object'
           ORDER BY rowid"""
        ).fetchall()


def test_single_scope_request_dedup_repair_summary_and_independent_confirmation(settings):
    with ExitStack() as stack:
        jobs, reply, worker, lead, other, mentor, path, root, child = setup_review(
            stack, settings, assigned=True
        )
        detail = overview(mentor, path, root)
        assert detail["state"] == "facts" and detail["confirmed_tasks"] == 0
        assert detail["confirmed_requirements"] is None and detail["requirements"] is None
        assert detail["remaining_seconds"].keys() == {"task"}
        assert child["id"] not in json.dumps(detail) and child["title"] not in json.dumps(detail)
        assert ask(other, path, detail, root).status_code == 404
        assert ask(mentor, path, detail, child).status_code == 404
        before = snapshot(lead, path)
        with ThreadPoolExecutor(2) as pool:
            responses = list(
                pool.map(lambda key: ask(mentor, path, detail, root, key), ("first", "second"))
            )
        assert [require(r, 200)["overview"]["state"] for r in responses] == ["queued", "queued"]
        assert len(jobs_for_mentor(jobs)) == 1
        reply.side_effect = [
            AnalysisReply(
                '{"body":"invalid","memory":{"category":"preference","source":"current_message","quote":"private"}}',
                20,
                8,
                28,
            ),
            AnalysisReply('{"body":"Check the first result before continuing."}', 22, 6, 28),
        ]
        assert run(worker) and not run(worker)
        assert reply.await_count == 2
        for call in reply.await_args_list:
            projected = context(call.args[0])
            assert projected["summary"]["scope"] == "task"
            assert set(projected) == {"request", "summary"}
            assert all(
                s not in json.dumps(projected)
                for s in (child["title"], root["id"], "reviewlead", "limitedmentor")
            )
        ready = overview(mentor, path, root)
        assert ready["state"] == "available" and ready["advice"].startswith("Check")
        assert (
            ready["revision"] == detail["revision"]
            and ready["generated_at"] >= ready["prepared_at"]
        )
        assert (
            require(ask(mentor, path, ready, root, "first"), 200)["overview"]["advice"]
            == ready["advice"]
        )
        assert not feed(lead, path, before["cursor"])["events"]
        assert not require(lead.get(path + "/jobs"), 200) or not any(
            row["id"] == jobs_for_mentor(jobs)[0][0]
            for row in require(lead.get(path + "/jobs"), 200)
        )
        scan(jobs)
        assert not run(worker) and len(jobs_for_mentor(jobs)) == 1
        task_url, result, criterion, material = prepare(lead, path, root)
        pending = overview(mentor, path, root)
        assert pending["advice"] is None and pending["confirmed_tasks"] == 0
        assert pending["work"][0]["help_needed"] == "review_result"
        assert pending["revision"] > ready["revision"]
        assert ask(mentor, path, ready, root).status_code == 409
        assert ask(mentor, path, pending, root, "first").status_code == 409
        verdict(mentor, result, 5, criterion, evidence=[material]).raise_for_status()
        completed = require(move(mentor, task_url, "complete", 6, result), 200)
        assert child["id"] not in json.dumps(completed)
        assert require(move(mentor, task_url, "complete", 6, result), 200) == completed
        confirmed = overview(mentor, path, root)
        assert confirmed["confirmed_tasks"] == 1 and confirmed["work"][0]["result_version"] == 1
        grant_team(lead, mentor, path)
        group = overview(mentor, path)
        assert group["confirmed_tasks"] == 1 and group["confirmed_requirements"] == 0
        assert group["directions"]["Backend"]["confirmed"] == 1
        assert group["requirements"] and group["decision_versions"].keys() >= {
            "requirements",
            "plan",
        }
        assert "submission_deadline" in group["remaining_seconds"]


@pytest.mark.parametrize("stage", ["queued", "running", "published"])
def test_periodic_team_review_is_retired_at_each_revocation_boundary(settings, stage):
    with ExitStack() as stack:
        jobs, reply, worker, lead, other, mentor, path, root, child = setup_review(stack, settings)
        grant = grant_team(lead, mentor, path)
        scan(jobs)
        first = overview(mentor, path)
        assert first["state"] == "queued" and first["confirmed_tasks"] == 0
        add(lead, route(path, root), 1, "LOCAL_BLOCKER_DESCRIPTION").raise_for_status()
        assert jobs_for_mentor(jobs)[-1][1] == "stale"
        assert ask(mentor, path, first).status_code == 409
        scan(jobs)
        scan(jobs)
        assert len(jobs_for_mentor(jobs)) == 2
        view = overview(mentor, path)
        assert view["state"] == "queued" and view["basis"] != first["basis"]
        assert "blocker" in view["work"][0]["risks"]
        assert view["work"][0]["blockers"] and view["work"][0]["help_needed"]
        before = snapshot(other, path)

        def revoke():
            require(command(lead, grant + "/revoke", "withdraw", expected_version=2), 200)

        async def answer(prompt):
            data = context(prompt)
            assert "LOCAL_BLOCKER_DESCRIPTION" not in json.dumps(data)
            assert data["summary"]["scope"] == "team"
            if stage == "running":
                revoke()
            return AnalysisReply('{"body":"MENTOR_ADVICE"}', 30, 7, 37)

        reply.side_effect = answer
        if stage == "queued":
            revoke()
        else:
            assert run(worker)
            if stage == "published":
                assert overview(mentor, path)["advice"] == "MENTOR_ADVICE"
                revoke()
        assert not run(worker)
        assert mentor.get(path + "/mentor/summary").status_code == 404
        assert ask(mentor, path, view).status_code == 404
        assert jobs_for_mentor(jobs)[-1][1] == ("succeeded" if stage == "published" else "stale")
        assert reply.await_count == int(stage != "queued")
        assert "MENTOR_ADVICE" not in json.dumps(feed(other, path, before["cursor"]))
        with jobs.database.transaction() as repo:
            assert not repo.connection.execute("SELECT 1 FROM mentor_overviews").fetchone()
            assert not repo.connection.execute(
                "SELECT 1 FROM chat_messages WHERE body='MENTOR_ADVICE'"
            ).fetchone()


def test_external_projection_unavailable_even_for_the_mentor(settings):
    with ExitStack() as stack:
        jobs, reply, worker, lead, other, mentor, path, root, child = setup_review(
            stack, settings, assigned=True, critical=True
        )
        add(lead, route(path, root), 1, "blocked").raise_for_status()
        current = overview(mentor, path, root)
        assert current["reason"] == "critical"
        assert current["work"][0]["help_needed"] == "resolve_critical_blocker"
        scan(jobs)
        job, token = jobs.claim(dialogue=True)
        with pytest.raises(DomainError) as error:
            jobs.context(job, token, external=True)
        assert error.value.code == "external_source_unavailable"
        assert jobs.context(job, token).pinned_grant is None
        assert mentor.get(path + "/external-processing/projections/" + job).status_code == 404
        assert not reply.await_count


def test_departed_reviewer_does_not_regain_assignment_by_new_invitation(settings):
    with ExitStack() as stack:
        jobs, reply, worker, lead, other, mentor, path, root, child = setup_review(
            stack, settings, assigned=True
        )
        original = overview(mentor, path, root)
        require(ask(mentor, path, original, root), 200)
        assert mentor.post(path + "/leave").status_code == 204
        joined(lead, mentor, path, "mentor")
        assert not run(worker) and not reply.await_count
        assert (
            mentor.get(path + "/mentor/summary", params={"task_id": root["id"]}).status_code == 404
        )
        assert not cards(snapshot(mentor, path))
        assert not jobs_for_mentor(jobs) or jobs_for_mentor(jobs)[-1][1] == "stale"


def reviewer_change(task, target, version):
    return {
        "field": "reviewer",
        "task_id": task["id"],
        "expected_version": version,
        "reviewer_membership_id": target,
        "reason": "Independent human verification",
    }


def test_selective_authority_loss_reappointment_and_aliases(settings):
    from test_governance import offer
    from test_sync import watch

    with ExitStack() as stack:
        jobs, reply, worker, lead, other, mentor, path, root, child = setup_review(
            stack, settings, assigned=True
        )
        team_grant = grant_team(lead, mentor, path)
        url = path + "/governance"
        question = require(
            command(
                other,
                path + "/mentor/questions",
                "original",
                task_id=root["id"],
                text="A request in the first review",
            ),
            201,
        )
        assert any(
            q["question_id"] == question["question_id"]
            for q in require(mentor.get(path + "/mentor/questions"), 200)
        )
        task_url, result, criterion, material = prepare(lead, path, root)
        assert any(n["kind"] == "review_requested" for n in watch(mentor, path)["items"])
        before = snapshot(mentor, path)
        bad = reviewer_change(root, root["assignee_membership_id"], 5)
        assert offer(lead, url, "self", "responsibility", bad)["status"] == "blocked"
        release = reviewer_change(root, None, 5)
        denied = command(
            other,
            url + "/proposals",
            "forged",
            decision_kind="responsibility",
            expected_version=require(other.get(url), 200)["version"],
            payload=release,
        )
        assert denied.status_code == 403
        assert offer(lead, url, "release", "responsibility", release)["status"] == "accepted"
        assert feed(mentor, path, before["cursor"])["reason"] == "scope_changed"
        assert overview(mentor, path)["work"]
        assert mentor.get(result).status_code == 404
        assert (
            mentor.get(path + "/mentor/summary", params={"task_id": root["id"]}).status_code == 404
        )
        assert not watch(mentor, path)["items"]
        assert not require(mentor.get(path + "/mentor/questions"), 200)
        assert not verdict(mentor, result, 6, criterion, evidence=[material]).is_success
        assert not verdict(lead, result, 6, criterion, evidence=[material]).is_success
        missing = require(lead.get(task_url), 200)
        assert missing["reviewer_membership_id"] is None
        assert any(row["code"] == "reviewer_unavailable" for row in missing["impact"]["reasons"])
        assert offer(lead, url, "replay", "responsibility", release)["status"] == "blocked"
        assignment = reviewer_change(root, root["reviewer_membership_id"], 6)
        with ThreadPoolExecutor(2) as pool:
            outcomes = list(
                pool.map(
                    lambda key: offer(lead, url, key, "responsibility", assignment), ("a", "b")
                )
            )
        assert sorted(o["status"] for o in outcomes) == ["accepted", "blocked"]
        assert overview(mentor, path, root)["work"][0]["version"] == 7
        assert overview(mentor, path)["confirmed_tasks"] == 0
        assert not require(mentor.get(path + "/mentor/questions"), 200)
        assert not any(n["kind"] == "review_requested" for n in watch(mentor, path)["items"])
        assert not verdict(mentor, result, 7, criterion, evidence=[material]).is_success
        require(command(lead, team_grant + "/revoke", "withdraw", expected_version=2), 200)
        assert mentor.get(path + "/mentor/summary").status_code == 404
        assert set(cards(snapshot(mentor, path))) == {root["id"]}


def test_collective_reviewer_needs_current_majority_and_no_return_of_earlier_events(settings):
    from test_governance import activate_collective, offer, votes

    with ExitStack() as stack:
        jobs, reply, worker, lead, other, mentor, path, root, child = setup_review(stack, settings)
        url = path + "/governance"
        activate_collective([lead, other], url)
        card = snapshot(mentor, path)
        ref = card["access"]["membership_id"]
        appointment = reviewer_change(root, ref, 1)
        p = offer(lead, url, "voted", "responsibility", appointment)
        assert p["status"] == "pending" and not cards(snapshot(mentor, path))
        approved = votes([lead, other], url, p, ["yes", "yes"], "review")
        assert approved["status"] == "accepted"
        assert set(cards(snapshot(mentor, path))) == {root["id"]}
        add(lead, route(path, root), 2, "visible only during the appointment").raise_for_status()
        release = offer(lead, url, "unassign", "responsibility", reviewer_change(root, None, 3))
        assert votes([lead, other], url, release, ["yes", "yes"], "release")["status"] == "accepted"
        assert not cards(snapshot(mentor, path))
        changed = feed(mentor, path, card["cursor"])
        assert changed["reason"] == "scope_changed" and not changed["events"]
        assert root["id"] not in json.dumps(changed)


def test_v45_review_scope_upgrade_keeps_rows_and_rejects_reentered_legacy_grant(
    settings, monkeypatch
):
    import sqlite3

    from test_planning import create_app
    from test_retention import snapshot as tables

    from backend.database import store

    with monkeypatch.context() as legacy:
        legacy.setattr(store, "SCHEMA_VERSION", 44)
        app = create_app(settings)
        with browser(app) as lead, browser(app) as mentor:
            register(lead, "lead").raise_for_status()
            user = register(mentor, "advisor").json()["id"]
            path, _, (root, _) = materialize(lead, mentor=mentor, change=reviewer_plan(lead, user))
            assert overview(mentor, path, root)["work"]
            mentor.post(path + "/leave").raise_for_status()
            joined(lead, mentor, path, "mentor")
            cookies = mentor.cookies
        db = app.state.auth.database
        data = tables(db)
        assert len(data) == 124 and data["tasks"][1]
    with monkeypatch.context() as fault:
        fault.setattr(store, "REVIEW_SCOPE_SCHEMA", (*store.REVIEW_SCOPE_SCHEMA, "INVALID DDL"))
        with pytest.raises(sqlite3.OperationalError):
            db.initialize()
    with db.transaction() as repo:
        c = repo.connection
        assert c.execute("PRAGMA user_version").fetchone() == (44,)
        assert c.execute(
            "SELECT type FROM sqlite_schema WHERE name='sync_reviewer_update'"
        ).fetchone() == ("trigger",)
        assert (
            c.execute("SELECT 1 FROM sqlite_schema WHERE name='current_task_reviewers'").fetchone()
            is None
        )
    assert data == tables(db)
    for _ in range(2):
        db.initialize()
        assert data == tables(db)
        with db.transaction() as repo:
            c = repo.connection
            assert c.execute("PRAGMA user_version").fetchone() == (45,)
            assert c.execute("PRAGMA quick_check").fetchall() == [("ok",)]
            assert not c.execute("PRAGMA foreign_key_check").fetchall()
            assert not c.execute("SELECT 1 FROM current_task_reviewers").fetchall()
    with browser(create_app(settings), cookies=cookies) as reviewer:
        assert (
            reviewer.get(path + "/mentor/summary", params={"task_id": root["id"]}).status_code
            == 404
        )
        assert not cards(snapshot(reviewer, path))
