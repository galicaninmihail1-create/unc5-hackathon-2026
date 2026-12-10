"""Working projection regressions across kickoff, execution and access boundaries."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Event
from uuid import uuid4

import pytest
from test_auth import COOKIE, browser, register
from test_cases import manual
from test_execution import add, decision, materialize, resolve, route
from test_launch import decide, initialize, make_passport, preliminary, select
from test_planning import approve, content, create_app, save
from test_results import move, revision, verdict
from test_verification import require

from backend.database.store import Database
from backend.services import work_state
from backend.services.work_progress import work_progress

PROJECTION = "/work-state"


def snapshot(client, path, **params):
    return require(client.get(path + PROJECTION, params=params), 200)


def chapter(state, phase):
    return next(row for row in state["chapters"] if row["id"] == phase)


def board(state):
    return {card["id"]: card for card in state["kanban"]["cards"]}


def person(state, member):
    return next(row for row in state["world"]["participants"] if row["membership_id"] == member)


def test_kickoff_and_candidate_keep_the_active_basis(settings):
    app = create_app(settings)
    with browser(app) as lead:
        register(lead, "lead")
        project = require(lead.post("/api/v1/projects", json={"name": "New project"}), 201)
        first = snapshot(lead, "/api/v1/projects/" + project["id"])
        assert [row["order"] for row in first["chapters"]] == list(range(8))
        assert chapter(first, "team_assembly")["state"] == "available"
        assert chapter(first, "planning")["state"] == "unavailable"
        assert first["basis"]["case_status"] == "missing"
        assert first["basis"]["missing_event_fields"]
        assert not board(first) and len(first["world"]["participants"]) == 1
        assert first["world"]["participants"][0]["placement"] == "lobby"
        assert first["world"]["hako_availability"] == "unavailable"
        assert first["world"]["hako_activity"] == []
        assert all(metric["percent"] is None for metric in first["progress"].values())
        path, case, req, members = initialize(lead)
        approved = snapshot(lead, path)
        assert approved["basis"]["team_confirmation"] == "confirmed"
        assert approved["basis"]["effective_case_version_id"] == case["id"]
        assert chapter(approved, "research")["state"] == "completed"
        assert approved["progress"]["mandatory_requirements"]["state_counts"]["unplanned"] == 1
        pre = preliminary(lead, path, req, members)
        assert chapter(snapshot(lead, path), "team_assembly")["state"] == "completed"
        concept = select(lead, path, req)["data"]["selected_id"]
        chosen = snapshot(lead, path)
        assert chosen["basis"]["selected_concept_id"] == concept
        assert chapter(chosen, "concept")["state"] == "in_progress"
        decide(lead, path, "/working-roles/reconfirm", pre["version"], "refine").raise_for_status()
        make_passport(lead, path, req).raise_for_status()
        approved_passport = require(decide(lead, path, "/passport/approve", 1, "passport"), 200)
        ready = snapshot(lead, path)
        assert ready["basis"]["passport_id"] == approved_passport["id"]
        assert chapter(ready, "concept")["state"] == "completed"
        assert chapter(ready, "planning")["state"] == "available"
        save(lead, path, approved_passport["id"], content(members[0]["id"], req)).raise_for_status()
        assert chapter(snapshot(lead, path), "planning")["state"] == "in_progress"
        approve(lead, path).raise_for_status()
        planned = snapshot(lead, path)
        assert chapter(planned, "planning")["state"] == "completed"
        candidate = manual(lead, path, version=1)
        pending = snapshot(lead, path)
        assert pending["basis"]["case_version_id"] == candidate["id"]
        assert pending["basis"]["effective_case_version_id"] == case["id"]
        assert chapter(pending, "research")["limitations"] == ["candidate_case_pending"]
        assert pending["progress"] == planned["progress"]
        assert chapter(pending, "planning")["state"] == "completed"


def test_board_world_filters_and_parallel_work(settings):
    with browser(create_app(settings)) as lead:
        register(lead, "lead")

        def edit(_, __, ___, plan):
            plan["tasks"][0]["confirmation_policy"] = "self"
            plan["tasks"][1].update(phase="testing", depends_on=[], confirmation_policy="self")

        path, _, (root, independent) = materialize(lead, change=edit)
        url = route(path, root)
        legacy_before = require(lead.get(path + "/progress"), 200)
        for task in (root, independent):
            move(lead, route(path, task), "start", 1).raise_for_status()
        running = snapshot(lead, path)
        assert set(running["world"]["active_chapter_ids"]) >= {"development", "testing"}
        assert chapter(running, "development")["state"] == "in_progress"
        assert chapter(running, "testing")["state"] == "in_progress"
        assert len(person(running, root["assignee_membership_id"])["working_task_ids"]) == 2
        member_id = root["assignee_membership_id"]
        assert person(running, member_id)["primary_task_id"] is None
        assert person(running, member_id)["placement"] == "active_tasks"
        assert running["world"]["primary_team_focus_chapter_id"] == "development"
        assert running["world"]["team_focus_source"] == "active_work"
        focused = snapshot(lead, path, focus_task_id=independent["id"])
        assert person(focused, member_id)["primary_task_id"] == independent["id"]
        assert person(focused, member_id)["focus_source"] == "selected"
        assert focused["kanban"] == running["kanban"] and focused["progress"] == running["progress"]
        assert lead.get(path + PROJECTION, params={"focus_task_id": uuid4()}).status_code == 404
        filtered = snapshot(
            lead, path, phase="testing", membership_id=root["assignee_membership_id"]
        )
        assert list(board(filtered)) == [independent["id"]]
        assert filtered["chapters"] == running["chapters"]
        assert filtered["progress"] == running["progress"]
        first = add(lead, url, 2, "private blocker note").json()["execution"]["blockers"][0]["id"]
        second = next(
            row["id"]
            for row in require(add(lead, url, 3, "second reason"), 200)["execution"]["blockers"]
            if row["id"] != first
        )
        blocked = snapshot(lead, path)
        assert chapter(blocked, "development")["state"] == "blocked"
        card = board(blocked)[root["id"]]
        assert card["status"] == "blocked" and card["work_status"] == "in_progress"
        invalid_focus = lead.get(path + PROJECTION, params={"focus_task_id": root["id"]})
        assert invalid_focus.status_code == 422
        assert invalid_focus.json()["error"]["code"] == "focus_task_not_active"
        detail = require(lead.get(url), 200)
        assert card["actions"] == detail["actions"]
        assert {entry["id"] for entry in card["blockers"]} == {first, second}
        assert "private blocker note" not in str(blocked) and "history" not in card
        resolve(lead, url, first, 4).raise_for_status()
        assert [entry["id"] for entry in board(snapshot(lead, path))[root["id"]]["blockers"]] == [
            second
        ]
        resolve(lead, url, second, 5).raise_for_status()
        assert board(snapshot(lead, path))[root["id"]]["status"] == "in_progress"
        criterion = root["criteria"][0]["id"]
        result, _ = revision(lead, path, url, 6, criterion)
        move(lead, url, "submit_for_review", 7, result).raise_for_status()
        assert chapter(snapshot(lead, path), "development")["state"] == "waiting_review"
        assert move(lead, url, "complete", 8, result).status_code == 409
        verdict(lead, result, 8, criterion).raise_for_status()
        move(lead, url, "complete", 9, result).raise_for_status()
        done = snapshot(lead, path)
        assert chapter(done, "development")["state"] == "completed"
        assert done["progress"]["task_completion"]["confirmed_count"] == 1
        assert done["progress"]["mandatory_requirements"]["numerator"] == 0
        assert done["progress"]["task_completion"]["percent"] == 50
        decision(lead, route(path, independent), "defer", 2).raise_for_status()
        deferred = snapshot(lead, path)
        assert deferred["progress"]["task_completion"]["percent"] == 100
        assert deferred["progress"]["task_completion"]["excluded_deferred_count"] == 1
        assert deferred["progress"]["mandatory_requirements"]["denominator"] == 1
        decision(lead, route(path, independent), "cancel", 3).raise_for_status()
        canceled = snapshot(lead, path)
        assert canceled["progress"]["task_completion"]["excluded_canceled_count"] == 1
        assert canceled["progress"]["mandatory_requirements"]["numerator"] == 0
        assert require(lead.get(path + "/progress"), 200) == legacy_before


def test_work_acl_and_scoped_mentor_projection(settings):
    app = create_app(settings)
    with (
        browser(app) as lead,
        browser(app) as member,
        browser(app) as mentor,
        browser(app) as stranger,
        browser(app) as anonymous,
    ):
        for client, name in (
            (lead, "lead"),
            (member, "member"),
            (mentor, "mentor"),
            (stranger, "stranger"),
        ):
            register(client, name)

        def edit(path, _, __, plan):
            members = lead.get(path + "/members").json()
            reviewer = next(person["id"] for person in members if person["role"] == "mentor")
            extra = next(person["id"] for person in members if person["role"] == "member")
            plan["tasks"][0].update(
                confirmation_policy="reviewer",
                reviewer_membership_id=reviewer,
                additional_assignee_membership_ids=[extra],
            )

        path, _, (root, child) = materialize(lead, member=member, mentor=mentor, change=edit)
        assert anonymous.get(path + PROJECTION).status_code == 401
        assert stranger.get(path + PROJECTION).status_code == 404
        assert lead.get(path + PROJECTION, params={"membership_id": uuid4()}).status_code == 404
        lead.put(
            "/api/v1/users/me/avatar", json={"expected_version": 0, "data": {"body": "orb"}}
        ).raise_for_status()
        assert (
            person(snapshot(member, path), root["assignee_membership_id"])["avatar"]["body"]
            == "orb"
        )
        assigned = snapshot(member, path, mine=True)
        assert list(board(assigned)) == [root["id"]]
        assert assigned["progress"]["task_completion"]["task_count"] == 2
        projection = snapshot(mentor, path)
        assert projection["scope"] == "assigned_reviews"
        assert projection["progress"] is None and projection["milestones"] == []
        assert (
            projection["world"]["hako_activity"] == []
            and projection["world"]["recent_events"] == []
        )
        assert list(board(projection)) == [root["id"]]
        assert not person(projection, root["reviewer_membership_id"])["assigned_task_ids"]
        assert child["id"] not in str(projection)
        assert "online" not in str(projection) and "planning_constraints" not in str(projection)
        member.post(path + "/leave").raise_for_status()
        assert member.get(path + PROJECTION).status_code == 404
        assert len(snapshot(lead, path)["world"]["participants"]) == 2
        with Database(settings.database_path).transaction(write=True) as repo:
            repo.connection.execute("UPDATE sessions SET expires_at=0")
        assert lead.get(path + PROJECTION).status_code == 401


def test_read_projection_is_one_sqlite_snapshot(settings, monkeypatch):
    app = create_app(settings)
    with browser(app) as lead:
        register(lead, "lead")
        path, _, (root, _) = materialize(lead)
        with closing(Database(settings.database_path).connect()) as conn:
            assert conn.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        paused, proceed = Event(), Event()
        original = work_state._review_tasks

        def pause_read(*args):
            result = original(*args)
            paused.set()
            assert proceed.wait(10)
            return result

        url = route(path, root)
        cookie = lead.cookies[COOKIE]
        with ThreadPoolExecutor(max_workers=1) as pool:
            with monkeypatch.context() as patch:
                patch.setattr(work_state, "_review_tasks", pause_read)
                with browser(app, cookies={COOKIE: cookie}) as reader:
                    pending = pool.submit(snapshot, reader, path)
                    try:
                        assert paused.wait(10)
                        decision(lead, url, "start", 1).raise_for_status()
                    finally:
                        proceed.set()
                    old = pending.result(10)
        assert board(old)[root["id"]]["status"] == "todo"
        assert old["progress"]["task_completion"]["status_counts"]["in_progress"] == 0
        assert "plan_task_started" not in {event["kind"] for event in old["world"]["recent_events"]}
        new = snapshot(lead, path)
        assert board(new)[root["id"]]["status"] == "in_progress"
        assert new["progress"]["task_completion"]["status_counts"]["in_progress"] == 1


@pytest.mark.parametrize("scheduled", [False, True])
def test_indicator_basis_and_defense_default(scheduled):
    plan = {"data": {"demo_not_applicable_reason": "Event has no demo"}}
    required = {"mandatory": True, "state": "confirmed"}
    optional = {"mandatory": False, "state": "not_fulfilled"}
    basis = {
        "plan_id": "plan",
        "requirements_revision_id": "reqs",
        "defense_at": "2026-12-10T09:00:00Z" if scheduled else None,
    }
    metrics = work_progress(basis, plan, [], {"required": required, "optional": optional}, [])
    assert len(metrics) == 4
    assert metrics["mandatory_requirements"]["percent"] == 100
    assert metrics["task_completion"]["basis_state"] == "empty"
    assert metrics["task_completion"]["percent"] is None
    defense = metrics["defense_readiness"]
    if scheduled:
        assert (defense["numerator"], defense["denominator"], defense["percent"]) == (1, 12, 8.33)
        assert (
            next(row for row in defense["items"] if row["id"] == "demonstration")["state"]
            == "not_applicable"
        )
        assert (
            next(row for row in defense["items"] if row["id"] == "presentation")["state"]
            == "unknown"
        )
    else:
        assert defense["reason"] == "defense_checklist_undefined"
        assert defense["percent"] is None
    assert metrics["critical_readiness"]["percent"] is None


def test_metrics_track_failed_integration_candidate_and_recovery(settings):
    from test_technical import exercise_integration

    snapshots = {}

    def inspect_work(stage, client, path):
        snapshots[stage] = snapshot(client, path)

    app = create_app(settings)
    with browser(app) as lead, browser(app) as reviewer:
        exercise_integration(lead, reviewer, negative=True, inspect_work=inspect_work)
    scores = {stage: state["progress"] for stage, state in snapshots.items()}
    for stage in ("confirmed", "recovered_run", "candidate"):
        assert scores[stage]["critical_readiness"]["percent"] == 100
        assert scores[stage]["mandatory_requirements"]["percent"] == 100
    for stage in ("negative_run", "stale"):
        assert scores[stage]["critical_readiness"]["percent"] == 0
        assert scores[stage]["mandatory_requirements"]["percent"] == 0
        assert scores[stage]["task_completion"]["percent"] == 50
        assert scores[stage]["mandatory_requirements"]["state_counts"]["needs_review"] == 1
        assert snapshots[stage]["milestones"][0]["state"] == "needs_review"
    assert scores["stale"]["task_completion"]["stale_done_count"] == 1
    assert scores["confirmed"]["defense_readiness"]["numerator"] >= 1
    assert scores["confirmed"]["defense_readiness"]["percent"] < 100
    confirmed = snapshots["confirmed"]
    point_id = confirmed["milestones"][0]["id"]
    assert any(
        person["placement"] == "milestone" and person["last_confirmed_milestone_id"] == point_id
        for person in confirmed["world"]["participants"]
    )
    for stage, expected in {
        "demo_registered": "pending",
        "confirmed": "confirmed",
        "negative_run": "pending",
        "recovered_run": "confirmed",
        "stale": "pending",
    }.items():
        items = scores[stage]["defense_readiness"]["items"]
        assert next(row for row in items if row["id"] == "demonstration")["state"] == expected
