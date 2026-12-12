"""Public R-01 and R-02 decisions with synthetic authenticated project participants."""

from contextlib import ExitStack
from datetime import UTC, datetime

from test_auth import browser, register
from test_lobby import INTERVAL, joined
from test_memberships import create
from test_planning import approve, content, create_app, save, setup
from test_verification import require


def command(client, url, key, **data):
    return client.post(url, json=data, headers={"Idempotency-Key": key})


def offer(client, governance, key, kind, payload, **extra):
    state = require(client.get(governance), 200)
    return require(
        command(
            client,
            governance + "/proposals",
            key,
            decision_kind=kind,
            payload=payload,
            expected_version=state["version"],
            **extra,
        ),
        201,
    )


def action(client, governance, proposal, name, key, **inputs):
    address = f"{governance}/proposals/{proposal['proposal_id']}/{name}"
    return require(
        command(client, address, key, expected_version=proposal["version"], **inputs), 200
    )


def votes(clients, governance, proposal, choices, prefix):
    for i, (client, value) in enumerate(zip(clients, choices, strict=True)):
        proposal = action(client, governance, proposal, "votes", f"{prefix}-{i}", vote=value)
    return proposal


def activate_collective(clients, governance):
    proposal = offer(
        clients[0],
        governance,
        "collective",
        "mode",
        {
            "mode": "collective",
            "reason": "Human decision on project governance",
        },
    )
    return votes(clients, governance, proposal, ["yes"] * len(clients), "collective")


def test_six_person_quorum_and_deadline(settings, monkeypatch):
    app = create_app(settings)
    current = [1800000000]
    monkeypatch.setattr(app.state.governance, "clock", lambda: current[0])
    with ExitStack() as stack:
        people = [stack.enter_context(browser(app)) for _ in range(6)]
        owner, *others = people
        for i, client in enumerate(people):
            register(client, f"voter{i}")
        path = create(owner)
        governance = path + "/governance"
        assert require(owner.get(governance), 200)["mode"] == "solo"
        for client in others:
            joined(owner, client, path)
        assert require(owner.get(governance), 200)["mode"] == "teamlead"

        payload = {"mode": "collective", "reason": "Choose a governance model"}
        first = offer(owner, governance, "first", "mode", payload)
        assert (first["eligible_count"], first["quorum"], first["required_yes"]) == (6, 4, 4)
        first = votes(people[:4], governance, first, ["yes", "yes", "yes", "no"], "first")
        assert first["status"] == "pending"
        current[0] = int(datetime.fromisoformat(first["deadline_at"]).timestamp())
        rejected = action(owner, governance, first, "finalize", "rejected")
        assert rejected["status"] == "rejected"
        assert require(owner.get(governance), 200)["mode"] == "teamlead"

        second = offer(owner, governance, "second", "mode", payload)
        second = votes(people[:4], governance, second, ["yes"] * 4, "second")
        assert second["status"] == "pending"
        second = votes(people[4:], governance, second, ["abstain", "no"], "remaining")
        assert (second["status"], second["yes"], second["abstain"]) == ("accepted", 4, 1)
        assert require(owner.get(governance), 200)["mode"] == "collective"


def test_collective_plan_applies_only_after_votes_and_assignment_consent(settings):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as member:
        lead_user = register(lead, "lead").json()
        register(member, "member")
        path, _, req, lead_id, passport = setup(lead, member=member, member_availability=[INTERVAL])
        governance = path + "/governance"
        plan = content(lead_id, req)
        require(save(lead, path, passport, plan), 200)
        assert activate_collective([lead, member], governance)["status"] == "accepted"
        state = require(lead.get(governance), 200)
        assert state["owner_id"] == lead_user["id"]
        assert state["coordinator_id"] is None
        assert approve(lead, path).status_code == 403
        assert require(lead.get(path + "/plan"), 200)["approved"] is None

        proposal = offer(
            member,
            governance,
            "approve-plan",
            "plan",
            {
                "expected_version": 1,
                "reason": "Approved project plan",
                "accepted_risk_reason": "Capacity reviewed with the participants",
            },
        )
        proposal = votes([lead, member], governance, proposal, ["yes", "yes"], "plan")
        assert proposal["status"] == "pending"
        approved = action(lead, governance, proposal, "responsibility", "take-plan-tasks")
        assert approved["status"] == "accepted", approved["error_code"]
        assert require(lead.get(path + "/plan"), 200)["approved"]["id"] == approved["result_ref"]


def test_roster_change_invalidates_ballots_and_owner_survives_lead_change(settings):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as member, browser(app) as newcomer:
        owner = register(lead, "owner").json()["id"]
        register(member, "member")
        register(newcomer, "newcomer")
        path = create(lead)
        target = joined(lead, member, path)["id"]
        governance = path + "/governance"
        assert activate_collective([lead, member], governance)["status"] == "accepted"
        payload = {"mode": "teamlead", "leader_id": target, "reason": "Choose a coordinator"}
        previous = offer(member, governance, "change", "mode", payload)
        previous = action(lead, governance, previous, "votes", "early", vote="yes")
        joined(lead, newcomer, path)
        endpoint = f"{governance}/proposals/{previous['proposal_id']}"
        assert require(lead.get(endpoint), 200)["status"] == "stale"
        assert (
            command(
                member,
                endpoint + "/votes",
                "stale",
                expected_version=previous["version"],
                vote="yes",
            ).status_code
            == 409
        )
        fresh = offer(member, governance, "fresh-change", "mode", payload)
        fresh = votes([lead, member, newcomer], governance, fresh, ["yes"] * 3, "new")
        assert fresh["status"] == "pending"
        accepted = action(member, governance, fresh, "responsibility", "accept-lead")
        assert accepted["status"] == "accepted", accepted
        state = require(lead.get(governance), 200)
        assert state["owner_id"] == owner
        assert state["coordinator_id"] == target
        assert approve(lead, path).status_code == 403
        assert member.delete(path).status_code == 403
        assert member.patch(path, json={"name": "Unauthorized rename"}).status_code == 403
        assert require(lead.patch(path, json={"name": "Administrative rename"}), 200)["name"] == (
            "Administrative rename"
        )


def test_delegation_requires_acceptance_is_scoped_and_can_be_revoked(settings, monkeypatch):
    app = create_app(settings)
    t = [1800000000]
    monkeypatch.setattr(app.state.governance, "clock", lambda: t[0])
    with browser(app) as lead, browser(app) as member, browser(app) as mentor:
        for i, browser_ in enumerate((lead, member, mentor)):
            register(browser_, f"person{i}")
        path = create(lead)
        joined(lead, member, path)
        mentor_id = joined(lead, mentor, path, "mentor")["id"]
        governance = path + "/governance"
        assert activate_collective([lead, member], governance)["status"] == "accepted"
        scope = {
            "recipient_id": mentor_id,
            "scope": "coordinator",
            "actions": ["plan"],
            "expires_at": datetime.fromtimestamp(t[0] + 90000, UTC).isoformat(),
            "reason": "Only plan decisions for the agreed period",
        }
        proposal = offer(member, governance, "grant", "delegate", scope)
        proposal = votes([lead, member], governance, proposal, ["yes", "yes"], "grant")
        assert proposal["status"] == "accepted"
        grant = require(mentor.get(governance + "/delegations"), 200)[0]
        address = f"{governance}/delegations/{grant['delegation_id']}"
        assert grant["status"] == "offered"
        assert require(mentor.get(governance), 200)["coordinator_id"] is None
        assert command(lead, address + "/accept", "no-proxy", expected_version=1).status_code == 403
        accepted = require(command(mentor, address + "/accept", "accept", expected_version=1), 200)
        assert accepted["status"] == "active"
        state = require(mentor.get(governance), 200)
        assert state["mode"] == "delegated" and state["coordinator_id"] == mentor_id
        blocked = offer(
            mentor,
            governance,
            "plan",
            "plan",
            {
                "expected_version": 0,
                "reason": "No draft has been created",
            },
        )
        assert blocked["status"] == "blocked" and blocked["error_code"] == "not_found"
        roles = offer(
            mentor,
            governance,
            "roles",
            "roles",
            {
                "expected_version": 0,
                "reason": "Requires a team vote",
            },
        )
        assert roles["status"] == "pending"
        assert "vote" not in roles["allowed_actions"]
        revoked = require(
            command(mentor, address + "/revoke", "revoke", expected_version=accepted["version"]),
            200,
        )
        assert revoked["status"] == "revoked"
        assert require(lead.get(governance), 200)["mode"] == "collective"
        assert require(mentor.get(governance), 200)["allowed_actions"] == []
        later = offer(member, governance, "second-grant", "delegate", scope)
        later = votes([lead, member], governance, later, ["yes", "yes"], "second-grant")
        second_grant = f"{governance}/delegations/{later['result_ref']}"
        require(command(mentor, second_grant + "/accept", "accept-later", expected_version=1), 200)
        t[0] += 90000
        assert require(mentor.get(governance), 200)["mode"] == "collective"
        assert require(mentor.get(governance), 200)["coordinator_id"] is None


def test_collective_reviewer_election_excludes_parties_and_reveals_no_history(settings):
    from test_discussions import work_issue
    from test_hako_discussions_http import write

    app = create_app(settings)
    with ExitStack() as stack:
        lead, subject, mentor, voter = [stack.enter_context(browser(app)) for _ in range(4)]
        for idx, client in enumerate((lead, subject, mentor, voter)):
            register(client, f"case_person_{idx}")
        path, _, issue = work_issue(lead, subject)
        target = next(
            row["id"]
            for row in require(lead.get(path + "/members"), 200)
            if row["role"] == "member"
        )
        candidate = joined(lead, mentor, path, "mentor")["id"]
        joined(lead, voter, path)
        endpoint = path + "/discussion-proposals"
        require(
            write(
                lead,
                endpoint,
                "discussion",
                problem_id=issue,
                invitee_ids=[target],
                intent="propose_and_join",
            ),
            202,
        )
        ballot = require(subject.get(endpoint), 200)[0]
        accepted = require(
            write(
                subject,
                f"{endpoint}/{ballot['id']}/decisions",
                "accept",
                semantic_version=1,
                expected_decision_version=0,
                action="accept",
            ),
            200,
        )
        group = path + "/discussions/" + accepted["discussion_id"]
        period = require(subject.get(group), 200)["admission_id"]
        assert (
            write(
                lead,
                group + "/removals",
                "remove",
                basis="safety",
                target_id=target,
                expected_period=period,
                reason="Private facts of the case",
            ).status_code
            == 204
        )
        disputes = path + "/discussion-disputes"
        case = require(subject.get(disputes), 200)[0]
        governance = path + "/governance"
        election = offer(
            subject,
            governance,
            "elect",
            "appoint_reviewer",
            {
                "recipient_id": candidate,
                "dispute_id": case["dispute_id"],
                "expected_version": case["version"],
                "reason": "Independent appointment",
            },
        )
        assert election["eligible_count"] == 1
        assert "vote" not in election["allowed_actions"]
        address = f"{governance}/proposals/{election['proposal_id']}"
        assert lead.get(address).status_code == 404
        assert mentor.get(address).status_code == 404
        brief = require(voter.get(address), 200)
        assert brief["payload"] == {"recipient_id": candidate}
        selected = action(voter, governance, brief, "votes", "elect-vote", vote="yes")
        assert selected["status"] == "accepted"
        assert selected["result_ref"] is None
        actions = disputes + "/" + case["dispute_id"] + "/actions"
        settled = require(
            write(mentor, actions, "accept", action="accept", expected_version=1), 200
        )
        assert settled["status"] == "under_review"
        assert mentor.get(group + "/messages").status_code == 404


def test_calendar_replan_checks_votes_consent_conflicts_and_current_plan(settings):
    from test_execution import materialize
    from test_planning import minute, window

    app = create_app(settings)
    with browser(app) as lead, browser(app) as member:
        register(lead, "lead")
        register(member, "member")
        path, approved, (root, child) = materialize(lead, member=member)
        governance = path + "/governance"
        assert activate_collective([lead, member], governance)["status"] == "accepted"
        payload = {
            "field": "calendar",
            "task_id": child["id"],
            "expected_version": 1,
            "planned_start": minute(35),
            "planned_end": minute(55),
            "deadline": minute(55),
            "work_intervals": [window(35, 55)],
            "reason": "Move the check after the handoff",
        }

        def proposal(key, **overrides):
            return offer(member, governance, key, "replan", payload | overrides)

        reject = proposal("refused")
        reject = votes([lead, member], governance, reject, ["yes", "no"], "denied-replan")
        assert reject["status"] == "rejected"
        invalid = proposal(
            "overlap",
            planned_start=minute(10),
            planned_end=minute(45),
            work_intervals=[window(10, 45)],
        )
        invalid = votes([lead, member], governance, invalid, ["yes", "yes"], "overlap-vote")
        invalid = action(lead, governance, invalid, "responsibility", "overlap-confirm")
        assert (invalid["status"], invalid["error_code"]) == ("blocked", "calendar_replan_invalid")

        requested = proposal("calendar")
        competing = proposal("competing", planned_start=minute(34), work_intervals=[window(34, 55)])
        requested = votes([lead, member], governance, requested, ["yes", "yes"], "calendar-vote")
        assert requested["status"] == "pending"
        address = f"{path}/plan/tasks/{child['id']}"
        assert require(lead.get(address), 200)["version"] == 1
        completed = action(lead, governance, requested, "responsibility", "calendar-confirm")
        assert completed["status"] == "accepted", completed
        task = require(member.get(address), 200)
        assert task["id"] == child["id"] and task["version"] == 2
        assert datetime.fromisoformat(task["deadline"]) == datetime.fromisoformat(minute(55))
        assert task["history"][-1]["kind"] == "calendar_replanned"
        plan = require(lead.get(path + "/plan"), 200)
        assert plan["approved"]["id"] == approved["id"]
        assert plan["tasks"][0]["id"] == root["id"] and plan["tasks"][0]["version"] == 1
        assert (
            require(member.get(governance + "/proposals/" + competing["proposal_id"]), 200)[
                "status"
            ]
            == "stale"
        )
