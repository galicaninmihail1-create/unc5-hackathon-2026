"""A07–A10. Real human decisions, immutable baseline, resource and revision guards."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from time import time
from uuid import uuid4

import pytest
from test_auth import browser, register
from test_execution import add, decision, materialize, resolve, route
from test_governance import action, activate_collective, command, offer, votes
from test_hako_proactive import notices
from test_planning import create_app, minute, window
from test_technical import approve, create_technical_context, draft
from test_verification import require
from test_work_support import cards, grant_to, instant, problem, respond, team

from backend.services import hako_proactive


def overview(client, path):
    return require(client.get(path + "/work-support/route"), 200)


def patch(view, *changes, **fields):
    return {
        "field": "route",
        "expected_revision": view["revision"],
        "expected_basis": view["basis"],
        "changes": list(changes),
        "reason": "Change the active route",
        **fields,
    }


def delta(task, **changes):
    return {"task_id": task["id"], "expected_version": task["version"], **changes}


def schedule(start, end):
    return {
        "planned_start": minute(start),
        "planned_end": minute(end),
        "deadline": minute(end),
        "work_intervals": [window(start, end)],
    }


def test_http_obstacle_assistance_specialist_human_replan_restart_and_resume(settings):
    with ExitStack() as stack:
        app, path, (root, child), (lead, member, visitor) = team(stack, settings)
        project = path.split("/")[-1]
        governance = path + "/governance"
        url = route(path, root)
        require(decision(lead, url, "start", 1), 200)
        assert not overview(lead, path)["recommendations"]
        obstacle = problem(lead, url, "tool_exhausted", version=2)
        (own,) = cards(lead, path)
        assert "пакет продолжения" in str(own["private"]["suggested_steps"])
        assert member.get(path + "/work-support").json() == []
        respond(lead, path, own, "request_specialist", until=instant())
        (help_request,) = cards(member, path)
        assert visitor.get(path + "/work-support/route").status_code == 404
        respond(visitor, path, help_request, "accept", expected=404)
        connected = respond(member, path, help_request, "accept")
        respond(member, path, connected, "answer", advice="Carry over the approved schema.")
        assert "approved schema" in cards(lead, path)[0]["advice"]
        failed = respond(lead, path, cards(lead, path)[0], "report_unresolved")
        respond(lead, path, failed, "confirm_blocked")
        before = overview(lead, path)
        proposal = before["recommendations"][0]["proposal"]
        assert proposal["source_blocker_id"] == obstacle
        assert proposal["changes"][0]["additional_assignee_membership_ids"] == [
            child["assignee_membership_id"]
        ]
        assert before["affected_task_ids"] == [child["id"]]
        assert "approved schema" not in str(before)
        pending = offer(lead, governance, "replan", "replan", proposal)
        assert pending["status"] == "pending"
        assert lead.get(url).json()["additional_assignee_membership_ids"] == []
        pending = action(lead, governance, pending, "responsibility", "my-consent")
        assert pending["status"] == "pending" and overview(lead, path)["revision"] == 0
        accepted = action(member, governance, pending, "responsibility", "also-agree")
        assert accepted["status"] == "accepted", accepted
        working = require(member.get(url), 200)
        assert working["status"] == "blocked" and working["version"] == 4
        assert working["additional_assignee_membership_ids"] == [child["assignee_membership_id"]]
        assert overview(lead, path)["revision"] == 1
        assert overview(lead, path)["recommendations"] == []
        restored = require(resolve(member, url, obstacle, 4), 200)
        assert restored["status"] == "in_progress"
        assert restored["history"][-2]["kind"] == "route_replanned"
        app.state.auth.database.initialize()
        hako_proactive.scan(app.state.auth.database, settings, now=int(time()) + 4000)
        for client in (lead, member):
            assert cards(client, path) == []
            assert (
                notices(
                    client,
                    project,
                    {
                        "work_help_request",
                        "work_escalation",
                        "work_help_changed",
                        "critical_blocker_reminder",
                        "work_replan",
                    },
                )
                == []
            )


def test_collective_decline_stale_concurrency_and_active_calendar(settings):
    with ExitStack() as stack:
        app, path, (root, child), (lead, member, _) = team(stack, settings)
        gov = path + "/governance"
        activate_collective([lead, member], gov)
        url = route(path, root)
        task = require(decision(lead, url, "start", 1), 200)
        start = overview(lead, path)
        reservations = start["reservations"]
        reservations[-1]["window"] = {
            k: v.replace("+00:00", "Z") for k, v in window(105, 115).items()
        }
        payload = patch(
            start,
            delta(task, calendar=schedule(5, 35)),
            delta(child, calendar=schedule(35, 55)),
            reservations=reservations,
        )

        def agree(key):
            row = offer(member, gov, key, "replan", payload)
            row = votes([lead, member], gov, row, ["yes", "yes"], key + "-vote")
            return action(lead, gov, row, "responsibility", key + "-lead")

        item = agree("reject")
        denied = action(member, gov, item, "decline-responsibility", "decline")
        assert denied["status"] == "rejected"
        assert overview(lead, path)["revision"] == 0
        first = agree("first")
        second = agree("second")
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(
                pool.map(
                    lambda row: command(
                        member,
                        gov + "/proposals/" + row["proposal_id"] + "/responsibility",
                        "accept-" + row["proposal_id"],
                        expected_version=row["version"],
                    ),
                    (first, second),
                )
            )
        assert sorted(r.status_code for r in outcomes) == [200, 409]
        assert next(r for r in outcomes if r.status_code == 200).json()["status"] == "accepted"
        current = overview(lead, path)
        assert current["revision"] == 1 and current["reservations"][-1] == reservations[-1]
        assert current["history"][0]["revision"] == 1
        assert require(lead.get(url), 200)["version"] == 3
        assert require(lead.get(route(path, child)), 200)["version"] == 2
        stale = command(
            lead,
            gov + "/proposals",
            "stale",
            expected_version=lead.get(gov).json()["version"],
            decision_kind="replan",
            payload=payload,
        )
        assert stale.status_code == 409


def test_route_current_dependency_and_technical_contract_versions(settings):
    with ExitStack() as stack:
        app, path, (root, child), (lead, member, _) = team(stack, settings)
        gov = path + "/governance"
        first, second = root["assignee_membership_id"], child["assignee_membership_id"]
        _, _, _, contract, body, _ = create_technical_context(lead, path, second, first, root)
        ref = contract["id"]
        ready = overview(lead, path)
        change = patch(ready, delta(child, depends_on=[], contract_revision_ids=[ref]))
        proposed = offer(lead, gov, "alter", "replan", change)
        assert action(member, gov, proposed, "responsibility", "apply")["status"] == "accepted"
        live = require(lead.get(route(path, child)), 200)
        assert live["depends_on"] == []
        assert live["actions"]["start"]["allowed"]
        current = overview(lead, path)
        assert current["tasks"][1]["contract_revision_ids"] == [ref]
        pending = offer(
            lead, gov, "stale", "replan", patch(current, delta(live, depends_on=[root["id"]]))
        )
        candidate = require(
            draft(
                lead,
                path,
                "new",
                body | {"description": "Change the interface shape"},
                resource=contract["resource_id"],
                version=contract["version"],
            ),
            201,
        )
        changed = require(approve(lead, path, candidate, "new-approved"), 200)
        assert (
            require(member.get(gov + "/proposals/" + pending["proposal_id"]), 200)["status"]
            == "stale"
        )
        assert not require(lead.get(route(path, child)), 200)["actions"]["start"]["allowed"]
        view = overview(lead, path)
        latest = offer(
            lead,
            gov,
            "replace",
            "replan",
            patch(view, delta(live, contract_revision_ids=[changed["id"]])),
        )
        assert action(member, gov, latest, "responsibility", "new-ref")["status"] == "accepted"
        assert require(lead.get(route(path, child)), 200)["actions"]["start"]["allowed"]


def test_missing_resource_cycle_and_reserve_changes_are_atomic(settings):
    with ExitStack() as stack:
        app, path, (root, child), (lead, member, _) = team(stack, settings)
        gov = path + "/governance"
        view = overview(lead, path)
        proposals = [
            patch(view, delta(root, depends_on=[child["id"]])),
            patch(view, delta(root, contract_revision_ids=[str(uuid4())])),
            patch(view, delta(root, calendar=schedule(35, 65))),
            patch(view, delta(root, calendar=schedule(5, 35)), reservations=[]),
        ]
        for n, value in enumerate(proposals):
            row = offer(lead, gov, "invalid" + str(n), "replan", value)
            blocked = action(lead, gov, row, "responsibility", "agree" + str(n))
            assert blocked["status"] == "blocked"
            assert overview(lead, path) == view
        invalid = patch(view, delta(root, assignee_membership_id=str(uuid4())))
        response = command(
            lead,
            gov + "/proposals",
            "unavailable",
            expected_version=0,
            decision_kind="replan",
            payload=invalid,
        )
        assert response.status_code in {404, 422}
        assert overview(lead, path) == view


def test_delegate_replan_withdrawn_before_consent_and_no_revival(settings):
    with ExitStack() as stack:
        app, path, (root, child), (lead, member, mentor) = team(stack, settings, with_mentor=True)
        gov = path + "/governance"
        assert mentor.get(path + "/work-support/route").status_code == 404
        activate_collective([lead, member], gov)
        address, v = grant_to(
            lead, mentor, path, "coordinator", voters=[lead, member], actions=["replan"]
        )
        block = problem(lead, route(path, root), "person_unavailable")
        proposal = overview(mentor, path)["recommendations"][0]["proposal"]
        assert proposal["changes"][0]["assignee_membership_id"] == child["assignee_membership_id"]
        pending = offer(mentor, gov, "delegate", "replan", proposal)
        require(command(mentor, address + "/revoke", "stop", expected_version=v), 200)
        assert mentor.get(path + "/work-support/route").status_code == 404
        assert (
            require(member.get(gov + "/proposals/" + pending["proposal_id"]), 200)["status"]
            == "stale"
        )
        assert overview(lead, path)["revision"] == 0
        assert mentor.get(gov + "/proposals/" + pending["proposal_id"]).status_code == 404
        assert require(mentor.get(gov + "/proposals"), 200) == []
        require(resolve(lead, route(path, root), block, 2), 200)


def test_v37_rollback_upgrade_and_restart_with_existing_blocker(settings, monkeypatch):
    from sqlite3 import OperationalError

    from backend.database import store

    with monkeypatch.context() as legacy:
        legacy.setattr(store, "SCHEMA_VERSION", 36)
        app = create_app(settings)
        with browser(app) as lead:
            register(lead, "legacy")
            path, _, (root, _) = materialize(lead)
            data = require(add(lead, route(path, root), 1, "Preserve this blocker"), 200)
            identifier = data["execution"]["blockers"][0]["id"]
    database = app.state.auth.database
    with monkeypatch.context() as failure:
        failure.setattr(store, "COORDINATION_SCHEMA", (*store.COORDINATION_SCHEMA, "INVALID SQL"))
        with pytest.raises(OperationalError):
            database.initialize()
    with database.transaction() as repo:
        c = repo.connection
        assert c.execute("PRAGMA user_version").fetchone() == (36,)
        assert not c.execute("SELECT 1 FROM sqlite_schema WHERE name='work_support'").fetchone()
    database.initialize()
    database.initialize()
    hako_proactive.scan(database, settings)
    with database.transaction() as repo:
        c = repo.connection
        assert c.execute("PRAGMA user_version").fetchone() == (39,)
        assert c.execute("SELECT blocker_id FROM work_support").fetchall() == [(identifier,)]
        assert c.execute("PRAGMA quick_check").fetchone() == ("ok",)
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []


def test_solo_can_move_active_work_but_cannot_drop_requirements_or_self_approve(settings):
    app = create_app(settings)
    with browser(app) as owner:
        register(owner, "solo")
        path, approved, (root, child) = materialize(owner)
        current = overview(owner, path)
        change = patch(current, delta(child, calendar=schedule(35, 55)))
        governance = path + "/governance"
        state = require(owner.get(governance), 200)
        assert state["mode"] == "solo"
        modified = patch(current, delta(child, required=False, requirement_ids=[]))
        assert (
            command(
                owner,
                governance + "/proposals",
                "requirements",
                decision_kind="replan",
                expected_version=state["version"],
                payload=modified,
            ).status_code
            == 422
        )
        candidate = offer(owner, governance, "manual", "replan", change)
        assert candidate["status"] == "pending" and overview(owner, path) == current
        accepted = action(owner, governance, candidate, "responsibility", "approve")
        assert accepted["status"] == "accepted"
        assert owner.get(path + "/plan").json()["approved"] == approved
        assert overview(owner, path)["revision"] == 1


def test_active_reassignment_and_dependency_require_new_vote_on_relevant_change(settings):
    with ExitStack() as stack:
        app, path, (root, child), (lead, member, _) = team(stack, settings)
        url = route(path, root)
        active = require(decision(lead, url, "start", 1), 200)
        source = problem(lead, url, "person_unavailable", version=2)
        assert active["status"] == "in_progress"
        gov = path + "/governance"
        proposal = overview(lead, path)["recommendations"][0]["proposal"]
        first = offer(lead, gov, "pending", "replan", proposal)
        updated = require(add(lead, url, 3, "New observation", key="extra"), 200)
        assert lead.get(gov + "/proposals/" + first["proposal_id"]).json()["status"] == "stale"
        new = overview(lead, path)
        reassignment = patch(
            new,
            delta(updated, assignee_membership_id=child["assignee_membership_id"]),
            source_blocker_id=source,
        )
        second = offer(lead, gov, "current", "replan", reassignment)
        result = action(member, gov, second, "responsibility", "accept")
        assert result["status"] == "accepted"
        updated = require(member.get(url), 200)
        assert updated["execution"]["work_status"] == "in_progress"
        assert updated["assignee_membership_id"] == child["assignee_membership_id"]
        assert updated["history"][-1]["kind"] == "route_replanned"
        assert cards(lead, path) == []
