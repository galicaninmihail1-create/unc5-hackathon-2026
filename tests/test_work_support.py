"""End-to-end, multi-session checks for addressed assistance and escalations."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import UTC, datetime
from time import time

import pytest
from test_auth import browser, register
from test_execution import add, materialize, resolve, route
from test_governance import activate_collective, command, offer, votes
from test_hako_proactive import notices
from test_lobby import joined
from test_planning import create_app
from test_verification import require

from backend.services import hako_proactive


def instant(seconds=3600):
    return datetime.fromtimestamp(int(time()) + seconds, UTC).isoformat()


def assign_child(lead):
    def choose(path, req, owner, plan):
        member = next(
            row for row in require(lead.get(path + "/members"), 200) if row["role"] == "member"
        )
        plan["tasks"][1].update(assignee_membership_id=member["id"], direction="Frontend")

    return choose


def team(stack, settings, *, with_mentor=False, child=True):
    app = create_app(settings)
    clients = [stack.enter_context(browser(app)) for _ in range(3)]
    for i, client in enumerate(clients):
        register(client, f"support{i}")
    lead, member, mentor = clients
    path, _, tasks = materialize(
        lead,
        member=member,
        mentor=mentor if with_mentor else None,
        change=assign_child(lead) if child else None,
    )
    return app, path, tasks, clients


def problem(client, url, cause="missing_information", version=1, *, key="signal"):
    task = require(
        command(
            client,
            url + "/blockers/identified",
            key,
            expected_version=version,
            kind="technical",
            description="WORK_DESCRIPTION_NEVER_COPY",
            circumstance=cause,
        ),
        200,
    )
    return next(b["id"] for b in task["execution"]["blockers"] if b["source"] == "manual")


def cards(client, path):
    response = client.get(path + "/work-support")
    assert response.headers["cache-control"] == "private, no-store"
    return require(response, 200)


def respond(client, path, card, action, *, key=None, expected=200, **fields):
    response = command(
        client,
        path + "/work-support/" + card["id"] + "/actions",
        key or f"{action}-{card['id']}-{card['version']}",
        expected_version=card["version"],
        expected_basis=card["basis"],
        action=action,
        **fields,
    )
    return require(response, expected)


def test_select_specialist_minimal_consent_decline_deferral_reply_and_withdrawal(settings):
    with ExitStack() as stack:
        app, path, (root, child), (lead, member, outsider) = team(stack, settings)
        url = route(path, root)
        problem(lead, url)
        project = path.split("/")[-1]
        (own,) = cards(lead, path)
        assert own["private"]["candidate_id"] == child["assignee_membership_id"]
        assert own["private"]["question_id"] and own["private"]["fallback"]
        assert cards(member, path) == []
        assert outsider.get(path + "/work-support").status_code == 404
        assert notices(member, project, {"work_help_request"}) == []
        respond(member, path, own, "accept", expected=404)
        until = instant()
        requested = respond(lead, path, own, "request_specialist", until=until)
        assert respond(lead, path, own, "request_specialist", until=until) == requested
        respond(lead, path, own, "request_specialist", until=instant(8100), expected=409)
        (other,) = cards(member, path)
        assert other["fact"] == own["private"]["specialist_preview"]
        assert other["private"] is None and "WORK_DESCRIPTION_NEVER_COPY" not in str(other)
        assert "request_specialist" not in other["allowed_actions"]
        assert len(notices(member, project, {"work_help_request"})) == 1
        respond(member, path, other, "defer", expected=422, until=instant(7200))
        later = respond(member, path, other, "defer", until=instant(600))
        assert later["contact_state"] == "deferred" and later["advice"] is None
        assert notices(member, project, {"work_help_request"}) == []
        hako_proactive.scan(app.state.auth.database, settings, now=int(time()) + 700)
        assert len(notices(member, project, {"work_help_request"})) == 1
        accepted = respond(member, path, later, "accept")
        assert accepted["contact_state"] == "accepted"
        respond(member, path, later, "decline", expected=409)
        respond(member, path, accepted, "answer", advice="Inspect the required field and its type.")
        (outcome,) = cards(lead, path)
        assert outcome["advice"] == "Inspect the required field and its type."
        assert respond(lead, path, outcome, "withdraw")["advice"] is None
        assert cards(member, path) == []
        assert lead.get(url).json()["status"] == "blocked"


@pytest.mark.parametrize(
    "reason",
    [
        "contradiction",
        "repeated_failure",
        "missing_information",
        "specialist_needed",
        "dependency_change",
        "requirement_risk",
        "deadline_risk",
        "integration_risk",
        "tool_exhausted",
        "service_unavailable",
        "person_unavailable",
        "security_risk",
    ],
)
def test_hako_initiatives_use_recorded_work_not_activity_and_do_not_duplicate(settings, reason):
    with ExitStack() as stack:
        app, path, (root, _), (lead, member, _) = team(stack, settings)
        assert cards(lead, path) == []
        url = route(path, root)
        problem(lead, url, reason)
        (own,) = cards(lead, path)
        assert own["fact"]["circumstance"] == reason
        assert own["severity"] == ("critical" if reason == "security_risk" else "warning")
        assert own["private"]["question_id"]
        proposals = path + "/discussion-proposals"
        (proposed,) = require(member.get(proposals), 200)
        assert proposed["origin"] == "hako" and proposed["discussion_id"] is None
        for _ in range(2):
            hako_proactive.scan(app.state.auth.database, settings)
        assert require(member.get(proposals), 200) == [proposed]
        assert cards(lead, path) == [own]
        assert require(member.get(path + "/discussions"), 200) == []


def test_ordinary_issue_without_candidate_and_private_refusal(settings):
    app = create_app(settings)
    with browser(app) as lead:
        register(lead, "alone")
        path, _, (root, _) = materialize(lead)
        require(add(lead, route(path, root), 1, "Single minor issue"), 200)
        (card,) = cards(lead, path)
        assert card["private"]["candidate_id"] is None
        assert card["private"]["question_id"] is None
        assert "request_specialist" not in card["allowed_actions"]
        assert card["severity"] == "warning" and not card["escalated"]
        dismissed = respond(lead, path, card, "dismiss")
        assert dismissed["allowed_actions"] == ["resume"]
        hako_proactive.scan(app.state.auth.database, settings)
        assert cards(lead, path) == [dismissed]


def test_refusal_expires_or_loses_scope_without_silent_consent(settings, monkeypatch):
    from backend.api import work_support

    with ExitStack() as stack:
        app, path, (root, child), (lead, member, _) = team(stack, settings)
        url = route(path, root)
        issue = problem(lead, url)
        respond(lead, path, cards(lead, path)[0], "request_specialist", until=instant())
        declined = respond(member, path, cards(member, path)[0], "decline")
        assert declined["contact_state"] == "declined"
        assert "request_specialist" not in cards(lead, path)[0]["allowed_actions"]
        require(resolve(lead, url, issue, 2), 200)
        assert cards(lead, path) == cards(member, path) == []
        problem(lead, url, version=3, key="new")
        respond(lead, path, cards(lead, path)[0], "request_specialist", until=instant(300))
        (pending,) = cards(member, path)
        monkeypatch.setattr(work_support, "time", lambda: time() + 301)
        assert cards(member, path) == []
        assert cards(lead, path)[0]["contact_state"] == "expired"
        respond(member, path, pending, "accept", expected=404)
        hako_proactive.scan(app.state.auth.database, settings, now=int(time()) + 301)
        assert notices(member, path.split("/")[-1], {"work_help_request"}) == []


def grant_to(lead, mentor, path, scope, *, voters=(), actions=None):
    mentor_id = next(
        x["id"] for x in require(lead.get(path + "/members"), 200) if x["role"] == "mentor"
    )
    governance = path + "/governance"
    item = offer(
        lead,
        governance,
        "grant-" + scope,
        "delegate",
        {
            "recipient_id": mentor_id,
            "scope": scope,
            "actions": actions or [],
            "expires_at": instant(100000),
            "reason": "Coordinate the current task",
        },
    )
    if voters:
        item = votes(voters, governance, item, ["yes"] * len(voters), "grant-" + scope)
    assert item["status"] == "accepted", item
    grant = require(mentor.get(governance + "/delegations"), 200)[0]
    endpoint = governance + "/delegations/" + grant["delegation_id"]
    active = require(
        command(mentor, endpoint + "/accept", "accept-" + scope, expected_version=1), 200
    )
    return endpoint, active["version"]


@pytest.mark.parametrize("scope", ["team_mentor", "coordinator"])
def test_staged_escalation_is_authority_bound_and_independent_from_private_help(settings, scope):
    with ExitStack() as stack:
        app, path, (root, child), (lead, member, mentor) = team(stack, settings, with_mentor=True)
        project = path.split("/")[-1]
        gov = path + "/governance"
        if scope == "coordinator":
            activate_collective([lead, member], gov)
        url = route(path, child)
        issue = problem(member, url)
        (own,) = cards(member, path)
        assert cards(lead, path) == cards(mentor, path) == []
        assert "confirm_blocked" not in own["allowed_actions"]
        report = respond(member, path, own, "report_unresolved")
        assert cards(lead, path) == []
        if scope == "coordinator":
            address, v = grant_to(
                lead, mentor, path, scope, voters=[lead, member], actions=["replan"]
            )
        else:
            address, v = grant_to(lead, mentor, path, scope)
        respond(member, path, report, "consent_escalation", expected=409)
        (current,) = cards(member, path)
        assert current["private"]["mentor_available"] is True
        reported = respond(member, path, current, "consent_escalation")
        receiver = mentor if scope == "coordinator" else lead
        (view,) = cards(receiver, path)
        assert view["role"] == "responsible" and view["private"] is None
        assert "WORK_DESCRIPTION_NEVER_COPY" not in str(view)
        assert len(notices(receiver, project, {"work_escalation"})) == 1
        revoked = respond(member, path, reported, "revoke_escalation")
        assert cards(receiver, path) == []
        assert not notices(receiver, project, {"work_escalation"})
        escalated = respond(member, path, revoked, "confirm_blocked")
        assert escalated["severity"] == "high"
        assert cards(mentor, path)[0]["private"] is None
        assert len(notices(mentor, project, {"work_escalation"})) == 1
        require(command(mentor, address + "/revoke", "stop", expected_version=v), 200)
        assert cards(mentor, path) == [] and notices(mentor, project, {"work_escalation"}) == []
        require(resolve(member, url, issue, 2), 200)
        hako_proactive.scan(app.state.auth.database, settings)
        assert cards(lead, path) == cards(member, path) == []
        assert not notices(lead, project, {"work_escalation"})


def test_critical_direct_escalation_reaches_only_current_scope(settings):
    with ExitStack() as stack:
        app, path, (root, _), (lead, member, mentor) = team(stack, settings, with_mentor=True)
        project = path.split("/")[-1]
        grant_to(lead, mentor, path, "team_mentor")
        observer = stack.enter_context(browser(app))
        register(observer, "observer")
        joined(lead, observer, path)
        issue = problem(lead, route(path, root), "security_risk")
        for client in (lead, member, mentor):
            (view,) = cards(client, path)
            assert view["severity"] == "critical"
            (alert,) = notices(client, project, {"work_critical"})
            assert alert["severity"] == "critical" and "WORK_DESCRIPTION_NEVER_COPY" not in str(
                alert
            )
        assert cards(observer, path) == notices(observer, project, {"work_critical"}) == []
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(
                pool.map(lambda _: hako_proactive.scan(app.state.auth.database, settings), range(2))
            )
        assert len(notices(mentor, project, {"work_critical"})) == 1
        require(resolve(lead, route(path, root), issue, 2), 200)
        assert not notices(mentor, project, {"work_critical"})


def test_private_repeated_checks_trigger_one_private_question_and_respect_refusal(settings):
    with ExitStack() as stack:
        app, path, (root, child), (lead, member, _) = team(stack, settings)
        url = route(path, root)
        require(add(lead, url, 1, "Ordinary obstacle"), 200)
        endpoint = path + "/work-support/tasks/" + root["id"] + "/attempts"

        def attempt(client, key, check):
            return command(
                client,
                endpoint,
                key,
                expected_task_version=2,
                hypothesis="PRIVATE_HYPOTHESIS",
                attempted_check=check,
                outcome="reproduced",
            )

        assert attempt(member, "third", "Someone else's check").status_code == 404
        first = require(attempt(lead, "first", "run public check"), 201)
        assert require(attempt(lead, "first", "run public check"), 201) == first
        require(attempt(lead, "same", "run public check"), 201)
        assert not lead.get(path + "/mini-dialogues").json()
        require(attempt(lead, "second", "try a different isolated example"), 201)
        (question,) = require(lead.get(path + "/mini-dialogues"), 200)
        assert question["scenario"] == "diagnostic_retry"
        assert cards(member, path) == member.get(path + "/mini-dialogues").json() == []
        assert "PRIVATE_HYPOTHESIS" not in str(member.get(path + "/work-support/route").json())
        require(
            command(
                lead,
                path + "/mini-dialogues/" + question["question_id"] + "/actions",
                "refuse",
                action="refuse",
                expected_state_version=1,
            ),
            200,
        )
        require(attempt(lead, "third", "retry with a new condition"), 201)
        hako_proactive.scan(app.state.auth.database, settings, now=int(time()) + 1000)
        (only,) = require(lead.get(path + "/mini-dialogues"), 200)
        assert only["state"] == "refused"
        assert notices(lead, path.split("/")[-1], {"critical_blocker_reminder"}) == []
        assert cards(member, path) == []


def test_reminders_address_reassignment_not_replay_and_new_approach(settings):
    from test_governance import action

    with ExitStack() as stack:
        app, path, (root, child), (lead, member, _) = team(stack, settings)
        project = path.split("/")[-1]
        url = route(path, root)
        problem(lead, url)
        (old,) = cards(lead, path)
        later = respond(lead, path, old, "still_working", until=instant(3000))
        hako_proactive.scan(app.state.auth.database, settings, now=int(time()) + 1500)
        assert not notices(lead, project, {"critical_blocker_reminder"})
        hako_proactive.scan(app.state.auth.database, settings, now=int(time()) + 3100)
        assert len(notices(lead, project, {"critical_blocker_reminder"})) == 1
        pending = offer(
            lead,
            path + "/governance",
            "new-owner",
            "responsibility",
            {
                "task_id": root["id"],
                "recipient_id": child["assignee_membership_id"],
                "expected_version": 2,
                "reason": "New assignee is available",
            },
        )
        applied = action(member, path + "/governance", pending, "responsibility", "take")
        assert applied["status"] == "accepted"
        assert cards(lead, path) == []
        assert not notices(lead, project, {"critical_blocker_reminder"})
        assert cards(member, path)[0]["private"]["question_id"] != old["private"]["question_id"]
        respond(lead, path, later, "dismiss", expected=404)
        assert lead.get(path + "/mini-dialogues").json()[0]["state"] == "stale"
        proposals = require(member.get(path + "/discussion-proposals"), 200)
        assert [p["state"] for p in proposals] == ["pending", "stale"]
        assert proposals[0]["decision"] is None
        hako_proactive.scan(app.state.auth.database, settings)
        assert require(member.get(path + "/discussion-proposals"), 200) == proposals


def test_review_intervals_and_private_scope_snapshots(settings):
    from test_lobby import EVENT
    from test_planning import BEGIN

    from backend.services.work_review import interval

    start = int(BEGIN.timestamp())
    assert interval(EVENT, settings, start) == 3 * 3600
    assert interval(EVENT, settings, start + 22 * 3600) == 30 * 60
    assert interval({}, settings, start) is None
    with ExitStack() as stack:
        app, path, (root, child), (lead, member, mentor) = team(stack, settings, with_mentor=True)
        project = path.split("/")[-1]
        for offset in (0, 10, 1200):
            hako_proactive.scan(app.state.auth.database, settings, now=start + offset)
        assert len(notices(lead, project, {"work_review"})) == 1
        assert notices(mentor, project, {"work_deadline", "work_review"}) == []
        assert require(mentor.get(path + "/work-support/review"), 200) == []
        own = require(member.get(path + "/work-support/review"), 200)
        assert all(item["task_id"] == child["id"] for item in own)
        assert "overdue" in require(lead.get(path + "/work-support/review"), 200)[0]["reasons"]


def test_public_blocker_and_practice_schemas_remain_unambiguous(settings):
    with ExitStack() as stack:
        _, path, (root, _), (lead, _, visitor) = team(stack, settings)
        api = require(lead.get("/openapi.json"), 200)
        models = api["components"]["schemas"]
        assert "circumstance" not in models["BlockerWrite"]["properties"]
        assert "circumstance" in models["WorkObstacleWrite"]["required"]
        assert set(models["Receipt"]["properties"]) == {"id", "resource_id", "version", "state"}
        assert list(models["PracticeReceipt"]["properties"]) == ["id"]
        assert "id" in models["PracticeCard"]["required"]
        key = "/api/v1/projects/{project_id}/practice"
        schema = api["paths"][key]["post"]["responses"]["201"]["content"]["application/json"]
        assert schema["schema"]["$ref"] == "#/components/schemas/PracticeReceipt"
        url = route(path, root) + "/blockers"
        item = {"expected_version": 1, "kind": "technical", "description": "Recheck the format"}
        detail = item | {"circumstance": "contradiction"}
        assert command(lead, url, "legacy-detail", **detail).status_code == 422
        assert command(lead, url + "/identified", "missing", **item).status_code == 422
        assert command(visitor, url + "/identified", "foreign", **detail).status_code == 404
        first = require(command(lead, url + "/identified", "observed", **detail), 200)
        assert require(command(lead, url + "/identified", "observed", **detail), 200) == first
        assert cards(lead, path)[0]["fact"]["circumstance"] == "contradiction"
        assert command(lead, url, "observed", **item).status_code == 409
        assert require(command(lead, url, "legacy", **(item | {"expected_version": 2})), 200)


@pytest.mark.parametrize("withdraw", [False, True])
def test_specialist_outside_dependency_needs_a_separate_discussion_vote(settings, withdraw):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as specialist:
        register(lead, "lead")
        register(specialist, "specialist")

        def parallel_work(path, req, owner, plan):
            assign_child(lead)(path, req, owner, plan)
            plan["tasks"][1].update(direction=plan["tasks"][0]["direction"], depends_on=[])

        path, _, (root, parallel) = materialize(lead, member=specialist, change=parallel_work)
        problem(lead, route(path, root), "specialist_needed")
        proposals = path + "/discussion-proposals"
        (own,) = cards(lead, path)
        assert own["private"]["candidate_id"] == parallel["assignee_membership_id"]
        respond(lead, path, own, "request_specialist", until=instant())
        assert require(specialist.get(proposals), 200) == []
        (contact,) = cards(specialist, path)
        respond(specialist, path, contact, "accept")
        (invite,) = require(specialist.get(proposals), 200)
        assert invite["origin"] == "hako" and invite["decision"] is None
        assert "contact_state" not in str(invite) and "candidate_id" not in str(invite)
        (other,) = require(lead.get(proposals), 200)
        assert other["decision"] is None
        ballots = proposals + "/" + invite["id"] + "/decisions"
        yes = dict(semantic_version=invite["version"], expected_decision_version=0, action="accept")
        assert require(command(lead, ballots, "first", **yes), 200)["state"] == "pending"
        assert require(lead.get(path + "/discussions"), 200) == []
        if withdraw:
            respond(lead, path, cards(lead, path)[0], "withdraw")
            assert require(specialist.get(proposals), 200)[0]["allowed_decisions"] == []
            require(command(specialist, ballots, "late", **yes), 409)
            assert require(specialist.get(path + "/discussions"), 200) == []
            # An obsolete machine invitation must not consume the manual proposal slot.
            require(
                command(
                    lead,
                    proposals,
                    "manual",
                    problem_id=invite["problem"]["id"],
                    invitee_ids=[parallel["assignee_membership_id"]],
                ),
                202,
            )
            assert require(specialist.get(proposals), 200)[0]["origin"] == "participant"
        else:
            assert (
                require(command(specialist, ballots, "second", **yes), 200)["state"] == "accepted"
            )
            assert len(require(specialist.get(path + "/discussions"), 200)) == 1
