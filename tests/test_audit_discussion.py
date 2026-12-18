"""PF22/PF41: only approved, structurally linked work is evidence for a discussion."""

from test_auth import browser, register
from test_discussion_dialogue import answer, ballot, group_message
from test_execution import add, materialize, route
from test_governance import action, offer
from test_hako import run
from test_hako_dialogue import context, setup_dialogue, state_url
from test_hako_discussions_http import write
from test_replanning import delta, overview, patch
from test_technical import approve, create_technical_context, draft, item, publish
from test_verification import require
from test_work_support import assign_child


def test_discussion_tracks_approved_route_contract_and_supersession(settings):
    app, _, fake, worker = setup_dialogue(settings)
    with browser(app) as lead, browser(app) as member:
        register(lead, "route_lead")
        register(member, "route_member")
        path, _, (root, child) = materialize(lead, member=member, change=assign_child(lead))
        owner, peer = root["assignee_membership_id"], child["assignee_membership_id"]
        _, _, _, contract, body, _ = create_technical_context(lead, path, peer, owner, root)
        gov = path + "/governance"
        change = patch(
            overview(lead, path),
            delta(child, depends_on=[], contract_revision_ids=[contract["id"]]),
        )
        proposal = offer(lead, gov, "alter", "replan", change)
        assert action(member, gov, proposal, "responsibility", "apply")["status"] == "accepted"
        url = route(path, child)
        current = require(member.get(url), 200)
        card = require(add(member, url, current["version"], "Confirm interface revision"), 200)
        issue = next(b["id"] for b in card["execution"]["blockers"] if b["source"] == "manual")
        proposals = path + "/discussion-proposals"
        require(
            write(
                lead,
                proposals,
                "propose",
                problem_id=issue,
                invitee_ids=[peer],
                intent="propose_and_join",
            ),
            202,
        )
        received = require(member.get(proposals), 200)[0]
        accepted = ballot(member, proposals, received, "join")
        group = path + "/discussions/" + accepted["discussion_id"]
        source = group_message(member, group, "question", "Which interface version applies?")
        job = require(answer(member, group, source), 202)
        assert run(worker)
        state = state_url(group + "/messages", job)
        assert require(member.get(state), 200)["response_id"]
        facts = context(fake.await_args.args[0])["work_facts"]
        assert facts["approved_technical_revision_ids"] == [contract["id"]]

        # A plain cross-reference in prose does not establish a dependency.
        note = item("component", "Notes", owner_id=owner, description=child["id"])
        publish(lead, path, "note", note)
        assert require(member.get(state), 200)["response_id"]
        followup = group_message(member, group, "follow", "Has the contract changed?")
        pending = require(answer(member, group, followup, "followup"), 202)
        revised = require(
            draft(
                lead,
                path,
                "change",
                body | {"description": "New interface"},
                resource=contract["resource_id"],
                version=contract["version"],
            ),
            201,
        )
        require(approve(lead, path, revised, "updated"), 200)
        run(worker)
        assert require(member.get(state), 200)["response_id"] is None
        assert require(member.get(state_url(group + "/messages", pending)), 200)["state"] == "stale"
        assert fake.await_count == 1
