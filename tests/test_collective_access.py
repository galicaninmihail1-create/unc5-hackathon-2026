"""Current authority and the ownerless legacy boundary, including the HTTP inbox."""

from contextlib import ExitStack
from datetime import UTC, datetime
from time import time

import pytest
from test_auth import ROOT, browser, register
from test_governance import action, activate_collective, command, offer, votes
from test_lobby import joined
from test_memberships import accept, approve, create, invite
from test_planning import create_app
from test_problem_conflict import create as room
from test_problem_conflict import prepare
from test_sync import INBOX, feed, snapshot, watch
from test_verification import require


def test_collective_without_physical_lead_and_ownerless_legacy_project(settings):
    with ExitStack() as stack:
        app, path, people, (_, a, b, _), reports = prepare(stack, settings)
        lead, owner, member, observer = people
        project = path.rsplit("/", 1)[1]
        governance = path + "/governance"
        assert activate_collective(people, governance)["status"] == "accepted"
        transfer = offer(
            lead,
            governance,
            "transfer",
            "ownership",
            {"recipient_id": a, "reason": "Owner remains in the project"},
        )
        transfer = votes(people, governance, transfer, ["yes"] * 4, "owner")
        assert action(owner, governance, transfer, "responsibility", "take")["status"] == "accepted"
        assert owner.post(path + "/leave").status_code == 409
        old_cursor = snapshot(member, path)["cursor"]
        assert lead.post(path + "/leave").status_code == 204
        assert lead.get(path).status_code == 404
        assert all(m["role"] != "teamlead" for m in require(member.get(path + "/members"), 200))
        state = require(member.get(governance), 200)
        assert state["mode"] == "collective" and state["coordinator_id"] is None
        assert state["eligible_count"] == 3
        assert project in {p["id"] for p in require(owner.get(ROOT + "/projects"), 200)}
        assert "membership_left" in {e["kind"] for e in feed(member, path, old_cursor)["events"]}
        assert snapshot(owner, path)["access"]["role"] == "member"
        assert member.post(path + "/invitations", json={"role": "member"}).status_code == 403
        link = invite(owner, path, max_uses=2)
        late = stack.enter_context(browser(app))
        register(late, "late")
        pending = require(accept(late, link), 200)
        assert snapshot(owner, path)["lobby"]["pending_participants"] == 1
        require(approve(owner, path, pending), 200)
        assert watch(late, path)["unread_count"] > 0
        group = room(owner, member, path, reports[0], [b], "private")
        assert observer.get(group).status_code == 404
        assert "remove" not in require(owner.get(group), 200)["allowed_actions"]
        # A vote cannot manufacture a TL without selecting a willing participant.
        remaining = [owner, member, observer, late]
        empty = offer(owner, governance, "empty", "mode", {"mode": "teamlead", "reason": "No one"})
        assert votes(remaining, governance, empty, ["yes"] * 4, "empty")["status"] == "blocked"
        consent = offer(
            member,
            governance,
            "lead",
            "mode",
            {"mode": "teamlead", "leader_id": b, "reason": "Named participant"},
        )
        consent = votes(remaining, governance, consent, ["yes"] * 4, "choose")
        assert consent["status"] == "pending"
        assert (
            action(member, governance, consent, "responsibility", "agreed")["status"] == "accepted"
        )
        assert require(owner.get(governance), 200)["coordinator_id"] == b
        assert member.delete(path + "/members/" + a).status_code == 409
        assert require(member.get(group), 200)["status"] == "active"

        # An absent TL with no confirmed alternative must not reopen an old project.
        with app.state.auth.database.transaction(write=True) as repo:
            conn = repo.connection
            conn.execute("DELETE FROM project_governance WHERE project_id=?", (project,))
            conn.execute("UPDATE project_memberships SET role='member' WHERE id=?", (b,))
        for client in (member, owner, late):
            assert require(client.get(ROOT + "/projects"), 200) == []
            assert require(client.get(INBOX), 200)["unread_count"] == 0
            for address in (path, path + "/snapshot", path + "/events", group, governance):
                assert client.get(address).status_code == 404
        assert accept(lead, link).status_code == 404


@pytest.mark.parametrize("end", ["expired", "revoked"])
def test_scoped_invite_mentor_grant_ends_before_next_request(settings, monkeypatch, end):
    app = create_app(settings)
    t = [int(time())]
    monkeypatch.setattr(app.state.governance, "clock", lambda: t[0])
    monkeypatch.setattr("backend.services.memberships.time", lambda: t[0])
    with ExitStack() as stack:
        people = [stack.enter_context(browser(app)) for _ in range(6)]
        for idx, client in enumerate(people):
            register(client, f"account{idx}")
        lead, other, delegate, newcomer, denied, waiting = people
        path = create(lead)
        joined(lead, other, path)
        m = joined(lead, delegate, path, "mentor")["id"]
        gov = path + "/governance"
        assert activate_collective([lead, other], gov)["status"] == "accepted"
        grant = offer(
            lead,
            gov,
            "select",
            "delegate",
            {
                "recipient_id": m,
                "scope": "coordinator",
                "actions": ["invite_mentor"],
                "expires_at": datetime.fromtimestamp(t[0] + 90000, UTC).isoformat(),
                "reason": "Invite another specialist",
            },
        )
        grant = votes([lead, other], gov, grant, ["yes", "yes"], "select")
        url = gov + "/delegations/" + grant["result_ref"]
        endpoint = path + "/invitations"
        assert delegate.post(endpoint, json={"role": "mentor"}).status_code == 403
        active = require(command(delegate, url + "/accept", "accept", expected_version=1), 200)
        assert delegate.post(endpoint, json={"role": "member"}).status_code == 403
        link = invite(delegate, path, role="mentor", max_uses=3, expires_in_seconds=172800)
        pending = require(accept(newcomer, link), 200)
        assert approve(delegate, path, pending).status_code == 403
        require(approve(lead, path, pending), 200)
        assert delegate.get(path + "/mentor/summary").status_code == 404
        requested = require(accept(waiting, link), 200)
        if end == "expired":
            t[0] += 90000
        else:
            require(
                command(delegate, url + "/revoke", "end", expected_version=active["version"]), 200
            )
        assert require(lead.get(gov), 200)["mode"] == "collective"
        assert delegate.post(endpoint, json={"role": "mentor"}).status_code == 403
        assert accept(denied, link).status_code == 404
        assert approve(lead, path, requested).status_code == 409
        assert waiting.get(path).status_code == 404
        assert denied.get(path).status_code == 404
        assert newcomer.get(path).status_code == 200


def test_developer_boundaries_combined_roles_and_last_place(settings):
    """DR-007 checks counts, not load. The role and event contracts both stop at 50."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from test_launch import initialize, preliminary
    from test_lobby import confirm, save_event, save_skills
    from test_lobby import snapshot as lobby

    app = create_app(settings)
    with ExitStack() as stack:
        lead = stack.enter_context(browser(app))
        register(lead, "creator")
        path, _, req, initial = initialize(lead)
        assert len(initial) == 1
        assert save_event(lead, path, version=1, expected_participants=0).status_code == 422
        assert save_event(lead, path, version=1, expected_participants=51).status_code == 422
        require(save_event(lead, path, version=1, expected_participants=50), 200)
        governance = path + "/governance"

        def check(count):
            state = require(lead.get(governance), 200)
            board = lobby(lead, path)
            assert board["active_participants"] == count == state["eligible_count"]
            assert state["mode"] == ("solo" if count == 1 else "teamlead")
            assert len([p for p in board["members"] if p["role"] != "mentor"]) == count

        check(1)
        link = invite(lead, path, max_uses=50)
        openings = []
        for number in range(2, 52):
            person = stack.enter_context(browser(app, client=(f"192.0.2.{number}", 40000)))
            register(person, f"person{number}")
            pending = require(accept(person, link), 200)
            if number <= 49:
                require(approve(lead, path, pending), 200)
                require(save_skills(person, path), 200)
                if number in {2, 6, 20}:
                    check(number)
            else:
                openings.append((person, pending))
        check(49)
        barrier = Barrier(2)

        def compete(candidate):
            barrier.wait(timeout=10)
            return approve(lead, path, candidate[1])

        with ThreadPoolExecutor(max_workers=2) as pool:
            result = list(pool.map(compete, openings))
        assert sorted(reply.status_code for reply in result) == [200, 409]
        winner = next(i for i, reply in enumerate(result) if reply.status_code == 200)
        accepted, failed = openings[winner], openings[1 - winner]
        assert result[1 - winner].json()["error"]["code"] == "team_capacity"
        assert failed[0].get(path).status_code == 404
        require(approve(lead, path, accepted[1]), 200)
        require(save_skills(accepted[0], path), 200)
        check(50)
        mentor = stack.enter_context(browser(app))
        register(mentor, "specialist")
        joined(lead, mentor, path, "mentor")
        check(50)
        roster = lobby(lead, path)
        require(confirm(lead, path, roster["lobby_version"], "All working members confirmed"), 200)
        people = [
            m
            for m in require(lead.get(path + "/members"), 200)
            if m["role"] != "mentor" and m["state"] == "active"
        ]
        roles = preliminary(lead, path, req, people)["data"]["assignments"]
        assert {x["membership_id"] for x in roles} == {m["id"] for m in people}
        assert len(roles) == 50
        assert all(m["primary"] == "Backend" and m["additional"] == ["QA"] for m in roles)
        assert accepted[0].post(path + "/leave").status_code == 204
        require(approve(lead, path, failed[1]), 200)
        check(50)
        assert lobby(lead, path)["confirmation_status"] != "confirmed"
        assert accepted[0].get(path + "/snapshot").status_code == 404


def test_owner_deletion_still_seals_a_collective_without_lead(settings):
    from test_account_lifecycle import ACCOUNT, DELETE, DELETE_BODY

    app = create_app(settings)
    with browser(app) as lead, browser(app) as owner, browser(app) as colleague:
        for i, browser_ in enumerate([lead, owner, colleague]):
            register(browser_, f"fellow{i}")
        path = create(lead)
        target = joined(lead, owner, path)["id"]
        joined(lead, colleague, path)
        gov = path + "/governance"
        voters = [lead, owner, colleague]
        assert activate_collective(voters, gov)["status"] == "accepted"
        transfer = offer(
            lead, gov, "transfer", "ownership", {"recipient_id": target, "reason": "Continuity"}
        )
        transfer = votes(voters, gov, transfer, ["yes"] * 3, "pass")
        assert action(owner, gov, transfer, "responsibility", "receive")["status"] == "accepted"
        assert lead.post(path + "/leave").status_code == 204
        assert require(owner.get(ACCOUNT + "/deletion-impact"), 200) == [
            {
                "project_id": path.rsplit("/", 1)[1],
                "transfer_ownership": True,
                "transfer_lead": False,
            }
        ]
        link = invite(owner, path)
        assert owner.request("DELETE", DELETE, json=DELETE_BODY).status_code == 204
        assert colleague.get(path).status_code == 404
        assert colleague.get(gov).status_code == 404
        assert require(colleague.get(INBOX), 200)["unread_count"] == 0
        assert accept(lead, link).status_code == 404
