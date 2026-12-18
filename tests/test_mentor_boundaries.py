"""An assigned task must not be a back door to the rest of the working plan (R-02)."""

import json
from contextlib import ExitStack
from time import time

import pytest
from test_auth import browser, register
from test_execution import add, materialize, route
from test_governance import activate_collective, command, offer, votes
from test_mentor_reviews import overview, setup_review
from test_planning import create_app
from test_shared_feedback import grant_team
from test_sync import feed, snapshot
from test_technical import BASE, approve, draft, item
from test_verification import require
from test_work_support import grant_to, instant, team


def test_reviewer_does_not_obtain_other_work_by_following_plan_and_resource_links(settings):
    with ExitStack() as stack:
        _, _, _, lead, _, mentor, path, root, child = setup_review(stack, settings, assigned=True)
        legacy = require(lead.post(path + "/tasks", json={"title": "LEGACY_PROTECTED"}), 201)
        other = route(path, child)
        add(lead, other, 1, "ONLY_A_DIFFERENT_TASK").raise_for_status()
        mine = route(path, root)
        plan = require(lead.get(path + "/plan"), 200)
        saved_plan = path + "/plan/versions/" + plan["approved"]["id"]
        assert child["id"] in lead.get(mine).text

        def restricted():
            assert child["id"] not in json.dumps(require(mentor.get(mine), 200))
            limited = require(mentor.get(path + "/plan"), 200)
            assert all(t["id"] == root["id"] for t in limited["tasks"])
            for fragment in (
                "ONLY_A_DIFFERENT_TASK",
                child["id"],
                child["title"],
                "skill_revisions",
            ):
                assert fragment not in json.dumps(limited)
            for url in (
                other,
                other + "/blockers",
                saved_plan,
                path + "/case",
                path + "/concepts",
                path + "/passport",
                path + "/working-roles",
                path + "/requirements",
                path + "/lobby",
                path + "/launch",
                path + "/progress",
                path + "/sprints",
            ):
                assert mentor.get(url).status_code == 404, url
            assert not require(mentor.get(path + "/tasks"), 200)
            assert not require(mentor.get(other + "/history"), 200)
            assert not require(mentor.get(path + "/plan/versions"), 200)
            assert mentor.get(path + "/decisions").status_code == 403
            assert not require(mentor.get(path + "/jobs"), 200)
            assert mentor.get(path + "/working-roles/versions/2").status_code == 404
            roster = require(mentor.get(path + "/members"), 200)
            assert len(roster) == 1 and roster[0]["role"] == "mentor"
            for kind in ("graph", "workload"):
                assert require(mentor.get(path + "/plan/" + kind), 200)[kind] is None
            assert "reviewmember" not in json.dumps(snapshot(mentor, path))

        restricted()
        grant = grant_team(lead, mentor, path)
        assert legacy["id"] in {x["id"] for x in require(mentor.get(path + "/tasks"), 200)}
        assert mentor.get(path + "/case").status_code == 200
        assert require(mentor.get(path + "/concepts"), 200)["approved"]
        assert require(mentor.get(path + "/requirements"), 200)["approved"]
        assert len(overview(mentor, path)["work"]) == 2
        for suffix in ("/working-roles", "/passport", "/working-roles/versions/2"):
            decision = require(mentor.get(path + suffix), 200)
            for hidden in (
                "member_signals",
                "availability",
                "evidence_fields",
                "preference_alignment",
            ):
                assert hidden not in json.dumps(decision)
        assert any(
            e["kind"] == "plan_approved" for e in require(mentor.get(path + "/decisions"), 200)
        )
        assert require(mentor.get(other), 200)["id"] == child["id"]
        assert mentor.get(other + "/results").status_code == 404
        assert mentor.get(path + "/memory").status_code == 403
        assert "skill_revisions" not in mentor.get(path + "/plan").text
        assert len(require(mentor.get(path + "/members"), 200)) == 3
        require(command(lead, grant + "/revoke", "withdraw", expected_version=2), 200)
        restricted()


def test_relations_are_filtered_from_one_assigned_dependent_task(settings):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as mentor:
        register(lead, "lead").raise_for_status()
        register(mentor, "advisor").raise_for_status()

        def configure(path, _req, _owner, plan):
            people = require(lead.get(path + "/members"), 200)
            advisor = next(item for item in people if item["role"] == "mentor")
            plan["tasks"][1].update(
                reviewer_membership_id=advisor["id"], confirmation_policy="reviewer"
            )

        path, _, (root, child) = materialize(lead, mentor=mentor, change=configure)
        mine = route(path, child)
        add(lead, mine, 1, "Current issue", related=root["id"]).raise_for_status()
        for url in (
            mine,
            mine + "/history",
            mine + "/blockers",
            path + "/plan",
            path + "/work-state",
        ):
            assert root["id"] in lead.get(url).text, url
            reply = mentor.get(url)
            require(reply, 200)
            assert root["id"] not in reply.text, url
        assert not any(
            b.get("prerequisite_status") for b in require(mentor.get(mine + "/blockers"), 200)
        )
        assert not overview(mentor, path, child)["confirmed_tasks"]


@pytest.mark.parametrize("end", ["expired", "revoked"])
def test_coordination_has_only_the_granted_decision_sources_and_no_stale_replay(
    settings, monkeypatch, end
):
    with ExitStack() as stack:
        app, path, (root, child), (lead, member, mentor) = team(stack, settings, with_mentor=True)
        people = [lead, member]
        gov = path + "/governance"
        tech = path + BASE
        source = item("component", "Concrete review", owner_id=root["assignee_membership_id"])
        draft_item = require(draft(lead, path, "before", source), 201)
        assert activate_collective(people, gov)["status"] == "accepted"
        before = snapshot(mentor, path)
        assert mentor.get(tech).status_code == 403
        assert mentor.get(path + "/concepts").status_code == 404
        assert not require(mentor.get(path + "/plan"), 200)["tasks"]
        grant, version = grant_to(
            lead,
            mentor,
            path,
            "coordinator",
            voters=people,
            actions=["architecture", "concept", "plan"],
        )
        rights = require(mentor.get(gov), 200)
        assert feed(mentor, path, before["cursor"])["reason"] == "scope_changed"
        active = snapshot(mentor, path)
        assert active["work"]["scope"] == "assigned_reviews"
        assert not active["technical"] and not active["requirements"]
        assert mentor.get(path + "/mentor/summary").status_code == 404
        assert mentor.get(path + "/requirements").status_code == 404
        assert mentor.get(path + "/passport").status_code == 404
        assert mentor.get(path + "/working-roles").status_code == 404
        assert require(mentor.get(path + "/concepts"), 200)["approved"]
        visible = require(mentor.get(path + "/plan"), 200)
        assert {entry["id"] for entry in visible["tasks"]} == {root["id"], child["id"]}
        assert visible["draft"] is None
        assert not any(
            term in json.dumps(visible) for term in ('"availability":', '"available_minutes":')
        )
        assert require(mentor.get(tech), 200)["resources"][0]["revision_id"] == draft_item["id"]
        ref = tech + "/revisions/" + draft_item["id"]
        assert require(mentor.get(ref), 200)["data"]["name"] == source["name"]
        assert (
            mentor.get(tech + "/resources/" + draft_item["resource_id"] + "/revisions").status_code
            == 403
        )
        assert approve(mentor, path, draft_item, "direct").status_code == 403
        assert draft(mentor, path, "not-drafting", source).status_code == 403
        payload = dict(
            resource_id=draft_item["resource_id"],
            revision_id=draft_item["id"],
            expected_version=draft_item["version"],
            reason="Confirmed current technical scope",
        )
        approved = offer(mentor, gov, "check", "architecture", payload)
        assert approved["status"] == "accepted"
        assert require(lead.get(tech), 200)["resources"][0]["state"] == "approved"
        if end == "expired":
            ts = int(time()) + 101000
            monkeypatch.setattr(app.state.governance, "clock", lambda: ts)
            monkeypatch.setattr("backend.services.governance_policy.time", lambda: ts)
            monkeypatch.setattr("backend.services.sync_feed.time", lambda: ts)
        else:
            require(command(mentor, grant + "/revoke", "end", expected_version=version), 200)
        assert mentor.get(ref).status_code == 403
        assert mentor.get(path + "/concepts").status_code == 404
        assert not require(mentor.get(path + "/plan"), 200)["tasks"]
        assert feed(mentor, path, active["cursor"])["reason"] == "scope_changed"
        assert mentor.get(gov + "/proposals/" + approved["proposal_id"]).status_code == 404
        if end == "revoked":
            target = next(
                row["id"]
                for row in require(lead.get(path + "/members"), 200)
                if row["role"] == "mentor"
            )
            new = offer(
                lead,
                gov,
                "renew",
                "delegate",
                dict(
                    recipient_id=target,
                    scope="coordinator",
                    actions=["roles"],
                    expires_at=instant(100000),
                    reason="Role decisions only",
                ),
            )
            new = votes(people, gov, new, ["yes", "yes"], "renew")
            url = gov + "/delegations/" + new["result_ref"]
            require(command(mentor, url + "/accept", "new-accept", expected_version=1), 200)
            assert require(mentor.get(path + "/working-roles"), 200)["approved"]
            assert mentor.get(ref).status_code == 403
            assert (
                command(
                    mentor,
                    gov + "/proposals",
                    "check",
                    decision_kind="architecture",
                    expected_version=rights["version"],
                    payload=payload,
                ).status_code
                == 404
            )
