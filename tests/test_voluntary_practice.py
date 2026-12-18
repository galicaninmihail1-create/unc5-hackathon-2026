"""§10.4 through HTTP. The participant controls every disclosure and actual start."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack

import pytest
from test_auth import browser, register
from test_execution import add, decision, materialize, resolve, route
from test_governance import action, activate_collective, command, offer, votes
from test_hako_proactive import notices
from test_planning import create_app
from test_replanning import delta, overview, patch
from test_verification import critical_plan, require
from test_work_support import grant_to, instant, team

from backend.services import hako_proactive


def cards(client, path):
    return require(client.get(path + "/practice"), 200)


def interest(client, path, task, direction="design", key="learn", code=201, consent=True):
    return require(
        command(
            client,
            path + "/practice",
            key,
            explicit_consent=consent,
            expected_source_version=require(client.get(path + "/plan"), 200)["approved"]["version"],
            task_id=task["id"],
            direction=direction,
        ),
        code,
    )


def choose(client, path, card, act, code=200, *, key=None, **data):
    return require(
        command(
            client,
            path + "/practice/" + card["id"] + "/actions",
            key or f"{act}-{card['id']}-{card['version']}",
            expected_version=card["version"],
            expected_basis=card["basis"],
            action=act,
            **data,
        ),
        code,
    )


def current(client, path):
    return cards(client, path)[0]


@pytest.mark.parametrize("reply", ["decline", "no_work"])
def test_declared_interest_specialist_manager_and_optional_completion(settings, reply):
    with ExitStack() as stack:
        app, path, (root, child), (lead, member, visitor) = team(stack, settings)
        project = path.split("/")[-1]
        url = route(path, root)
        interest(lead, path, root, code=422, consent=False)
        interest(lead, path, root, code=409)
        assert not cards(lead, path)
        require(decision(lead, url, "start", 1), 200)
        require(add(lead, url, 2, "PRIVATE_PRACTICE_CIRCUMSTANCE"), 200)
        receipt = interest(lead, path, root, "Frontend")
        assert interest(lead, path, root, "Frontend") == receipt
        first = current(lead, path)
        assert first["candidate_id"] == child["assignee_membership_id"]
        assert "exercise" not in first and not cards(member, path)
        choose(lead, path, first, "ask_manager", 403, explicit_consent=True)
        choose(lead, path, first, "ask_specialist", 422)
        assert not cards(member, path)
        choose(lead, path, first, "ask_specialist", explicit_consent=True)
        question = current(member, path)
        assert "PRIVATE_PRACTICE_CIRCUMSTANCE" not in str(question)
        assert set(question) == {
            "state",
            "roles",
            "version",
            "basis",
            "id",
            "direction",
            "request",
            "allowed_actions",
        }
        assert question["direction"] == "frontend"
        assert len(notices(member, project, {"work_capacity_request"})) == 1
        choose(visitor, path, question, "no_work", 404)
        choose(member, path, question, "defer", until=instant())
        hako_proactive.scan(app.state.auth.database, settings)
        assert not notices(member, project, {"work_capacity_request"})
        assert current(lead, path)["state"] == "deferred"
        assert "exercise" not in current(lead, path)
        choose(member, path, current(member, path), reply)
        assert not cards(member, path)
        ready = current(lead, path)
        assert ready["specialist_reply"] == reply and "exercise" not in ready
        choose(lead, path, ready, "ask_manager", 422, explicit_consent=False)
        choose(lead, path, ready, "ask_manager", explicit_consent=True)
        approval = current(lead, path)
        assert approval["roles"] == ["owner", "manager"] and "exercise" not in approval
        choose(lead, path, approval, "start", 403)
        choose(lead, path, approval, "permit")
        permitted = current(lead, path)
        assert permitted["exercise"]["synthetic_only"] is True
        assert root["title"] not in str(permitted["exercise"])
        assert "репозиторий" in permitted["exercise"]["isolation"]
        choose(lead, path, permitted, "start")
        assert current(lead, path)["state"] == "started"
        choose(lead, path, current(lead, path), "complete")
        done = current(lead, path)
        assert done["state"] == "completed" and not done["allowed_actions"]
        assert not cards(member, path)
        assert require(lead.get(url), 200)["version"] == 3
        assert not require(lead.get(path + "/skills/me/evidence"), 200)


def test_no_specialist_needs_actor_and_authority_and_stops_when_work_appears(settings):
    with ExitStack() as stack:
        app, path, (root, child), (lead, member, visitor) = team(stack, settings)
        entry = interest(member, path, child)
        card = current(member, path)
        assert card["id"] == entry["id"] and "candidate_id" not in card
        assert card["recipient_ids"] == [root["assignee_membership_id"]]
        assert not cards(lead, path)
        choose(member, path, card, "ask_manager", explicit_consent=True)
        manager = current(lead, path)
        assert manager["roles"] == ["manager"] and "direction" not in manager
        choose(member, path, current(member, path), "permit", 403)
        choose(lead, path, manager, "permit")
        assert not cards(lead, path)
        choose(member, path, current(member, path), "start")
        gov = path + "/governance"
        route_patch = patch(overview(lead, path), delta(child, depends_on=[]))
        pending = offer(lead, gov, "resume", "replan", route_patch)
        assert action(member, gov, pending, "responsibility", "accept")["status"] == "accepted"
        hako_proactive.scan(app.state.auth.database, settings)
        returned = current(member, path)
        assert returned["state"] == "return_to_work"
        assert returned["return_task_id"] == child["id"] and "exercise" not in returned
        assert len(notices(member, path.split("/")[-1], {"practice_return"})) == 1
        interest(member, path, child, key="again", code=409)


@pytest.mark.parametrize("answer", ["deny", "work_planned", "stop"])
def test_plans_and_human_refusal_prevent_an_exercise(settings, answer):
    with ExitStack() as stack:
        _, path, (_, child), (lead, member, _) = team(stack, settings)
        interest(member, path, child)
        choose(member, path, current(member, path), "ask_manager", explicit_consent=True)
        person = member if answer == "stop" else lead
        choose(person, path, current(person, path), answer)
        assert current(member, path)["state"] in {"declined", "return_to_work", "stopped"}
        assert "exercise" not in current(member, path)
        assert not cards(lead, path)


def test_collective_window_requires_real_ballots_and_hides_direction(settings):
    with ExitStack() as stack:
        _, path, (_, child), (lead, member, mentor) = team(stack, settings, with_mentor=True)
        gov = path + "/governance"
        activate_collective([lead, member], gov)
        interest(member, path, child)
        choose(member, path, current(member, path), "ask_manager", explicit_consent=True)
        voting = current(member, path)
        assert voting["state"] == "voting" and "exercise" not in voting
        assert not cards(lead, path) and not cards(mentor, path)
        url = gov + "/proposals/" + voting["proposal_id"]
        proposal = require(lead.get(url), 200)
        assert proposal["decision_kind"] == "practice_window"
        assert set(proposal["payload"]) == {"participant_id", "request"}
        assert mentor.get(url).status_code == 404
        first = votes([member], gov, proposal, ["yes"], "me")
        assert first["status"] == "pending" and "exercise" not in current(member, path)
        voted = votes([lead], gov, first, ["yes"], "team")
        assert voted["status"] == "accepted" and not voted["payload"]
        assert current(member, path)["state"] == "offered"
        assert "exercise" in current(member, path)
        choose(member, path, current(member, path), "stop")
        assert current(member, path)["state"] == "stopped"


def test_revoke_authority_while_practicing_and_do_not_reuse_prior_permission(settings):
    with ExitStack() as stack:
        _, path, (_, child), (lead, member, mentor) = team(stack, settings, with_mentor=True)
        activate_collective([lead, member], path + "/governance")
        grant, v = grant_to(
            lead, mentor, path, "coordinator", voters=[lead, member], actions=["responsibility"]
        )
        interest(member, path, child)
        choose(member, path, current(member, path), "ask_manager", explicit_consent=True)
        assert not cards(lead, path)
        approval = current(mentor, path)
        assert "direction" not in approval
        choose(mentor, path, approval, "permit")
        choose(member, path, current(member, path), "start")
        require(command(mentor, grant + "/revoke", "stop", expected_version=v), 200)
        assert not cards(mentor, path)
        assert current(member, path)["state"] == "stale"
        assert "exercise" not in current(member, path)


def test_cannot_leave_critical_coverage_or_revive_after_unblocking(settings):
    with browser(create_app(settings)) as lead, browser(create_app(settings)) as reviewer:
        register(lead, "lead")
        person = register(reviewer, "reviewer").json()["id"]
        path, _, (root, _) = materialize(lead, member=reviewer, change=critical_plan(lead, person))
        require(add(lead, route(path, root), 1, "Required blocker"), 200)
        interest(lead, path, root, code=409)
        assert not cards(lead, path)


def test_unblocking_wins_over_concurrent_start_and_mini_cancel_returns(settings):
    app = create_app(settings)
    with browser(app) as lead:
        register(lead, "lead")
        path, _, (root, _) = materialize(lead)
        url = route(path, root)
        first = require(add(lead, url, 1, "blocked"), 200)
        blocker = first["execution"]["blockers"][0]["id"]
        interest(lead, path, root)
        q = next(
            m
            for m in require(lead.get(path + "/mini-dialogues"), 200)
            if m["scenario"] == "optional_practice"
        )
        require(
            command(
                lead,
                path + "/mini-dialogues/" + q["question_id"] + "/actions",
                "refuse",
                expected_state_version=q["version"],
                action="refuse",
            ),
            200,
        )
        assert current(lead, path)["state"] == "stopped"
        interest(lead, path, root, key="again")
        choose(lead, path, current(lead, path), "ask_manager", explicit_consent=True)
        choose(lead, path, current(lead, path), "permit")
        allowed = current(lead, path)
        with ThreadPoolExecutor(max_workers=2) as pool:
            applying = pool.submit(
                command,
                lead,
                path + "/practice/" + allowed["id"] + "/actions",
                "concurrent",
                expected_version=allowed["version"],
                action="start",
                expected_basis=allowed["basis"],
            )
            require(resolve(lead, url, blocker, 2), 200)
            assert applying.result().status_code in {200, 409}
        assert current(lead, path)["state"] == "return_to_work"
        assert "exercise" not in current(lead, path)


def test_additional_role_specialist_can_point_to_work_but_not_assign_it(settings):
    with ExitStack() as stack:
        app, path, (root, child), (lead, member, _) = team(stack, settings)
        interest(member, path, child, "QA")
        first = current(member, path)
        assert first["candidate_id"] == root["assignee_membership_id"]
        choose(member, path, first, "ask_specialist", explicit_consent=True)
        request = current(lead, path)
        choose(lead, path, request, "work_found", 409, task_id=root["id"])
        choose(lead, path, request, "no_work")
        choose(member, path, current(member, path), "ask_manager", explicit_consent=True)
        choose(lead, path, current(lead, path), "permit")
        choose(member, path, current(member, path), "start")
        marked = offer(
            lead,
            path + "/governance",
            "transfer",
            "responsibility",
            {
                "task_id": child["id"],
                "recipient_id": root["assignee_membership_id"],
                "expected_version": 1,
                "reason": "Change responsibility",
            },
        )
        applied = action(lead, path + "/governance", marked, "responsibility", "accept")
        assert applied["status"] == "accepted"
        returned = current(member, path)
        assert returned["state"] == "return_to_work" and returned["reason"] == "assignment_changed"
        assert not cards(lead, path)


def test_extra_primary_work_offered_instead_of_automatic_exercise_or_assignment(settings):
    with ExitStack() as stack:
        _, path, (root, child), (lead, member, _) = team(stack, settings)
        interest(member, path, child, "Backend")
        choose(member, path, current(member, path), "ask_specialist", explicit_consent=True)
        choose(lead, path, current(lead, path), "work_found", task_id=root["id"])
        result = current(member, path)
        assert result["return_task_id"] == root["id"] and "exercise" not in result
        assert result["reason"] == "coordinate_assignment"
        assert (
            require(lead.get(route(path, root)), 200)["assignee_membership_id"]
            == root["assignee_membership_id"]
        )


def test_private_practice_respects_live_reservations_and_silence(settings):
    from datetime import datetime

    from test_planning import minute

    with ExitStack() as stack:
        app, path, (root, child), (lead, member, _) = team(stack, settings)
        require(add(lead, route(path, root), 1, "Waiting for inputs"), 200)
        interest(lead, path, root, "Frontend")
        choose(lead, path, current(lead, path), "ask_specialist", explicit_consent=True)
        assert "exercise" not in current(lead, path)
        hako_proactive.scan(
            app.state.auth.database,
            settings,
            now=int(datetime.fromisoformat(minute(62)).timestamp()),
        )
        assert not cards(member, path)
        assert current(lead, path)["reason"] == "reservation"
        assert not current(lead, path)["allowed_actions"]


def test_collective_withdrawal_cancels_pending_vote(settings):
    with ExitStack() as stack:
        app, path, (root, child), (lead, member, _) = team(stack, settings)
        gov = path + "/governance"
        activate_collective([lead, member], gov)
        interest(member, path, child)
        choose(member, path, current(member, path), "ask_manager", explicit_consent=True)
        before = current(member, path)
        address = gov + "/proposals/" + before["proposal_id"]
        proposal = require(lead.get(address), 200)
        choose(member, path, before, "stop")
        after = require(lead.get(address), 200)
        assert after["status"] == "stale" and not after["payload"]
        assert (
            command(
                lead, address + "/votes", "late", expected_version=proposal["version"], vote="yes"
            ).status_code
            == 409
        )
        assert current(member, path)["state"] == "stopped"
        assert "exercise" not in current(member, path)
