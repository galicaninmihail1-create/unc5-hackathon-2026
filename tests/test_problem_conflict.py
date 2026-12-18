"""Two R-03 rooms can never be combined by a project-level vote."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from threading import Barrier

from test_auth import browser, register
from test_execution import add, materialize, route
from test_governance import offer
from test_hako_discussions_http import write
from test_lobby import joined
from test_planning import create_app
from test_verification import require


def prepare(stack, settings):
    app = create_app(settings)
    clients = [stack.enter_context(browser(app)) for _ in range(4)]
    users = [register(c, f"person{i}").json()["id"] for i, c in enumerate(clients)]
    lead, one, two, observer = clients
    path, _, tasks = materialize(lead, member=one)
    joined(lead, two, path)
    joined(lead, observer, path)
    ids = {x["user_id"]: x["id"] for x in require(lead.get(path + "/members"), 200)}
    reports = []
    for i, task in enumerate(tasks):
        data = require(
            add(lead, route(path, task), 1, f"Integration side {i}", key=f"issue-{i}"), 200
        )
        reports.append(
            next(b["id"] for b in data["execution"]["blockers"] if b["source"] == "manual")
        )
    return app, path, clients, [ids[u] for u in users], reports


def ballot(client, path, proposal, key, choice="accept"):
    return write(
        client,
        path + "/discussion-proposals/" + proposal["id"] + "/decisions",
        key,
        action=choice,
        semantic_version=proposal["version"],
        expected_decision_version=proposal["decision_version"],
    )


def invite(lead, guest, path, issue, members, key, *, reopen=False):
    inbox = path + "/discussion-proposals"
    url = path + "/discussion-reopen-proposals" if reopen else inbox
    require(
        write(lead, url, key, problem_id=issue, invitee_ids=members, intent="propose_and_join"), 202
    )
    return next(
        row
        for row in require(guest.get(inbox), 200)
        if row["state"] == "pending"
        and row["problem"]["id"] == issue
        and row["origin"] == "participant"
    )


def create(lead, guest, path, issue, members, key):
    invitation = invite(lead, guest, path, issue, members, key)
    accepted = require(ballot(guest, path, invitation, key + "-join"), 200)
    group = path + "/discussions/" + accepted["discussion_id"]
    own = require(guest.get(group), 200)
    require(
        write(
            guest,
            group + "/messages",
            key + "-private",
            body=key + "-internal",
            expected_period=own["admission_id"],
        ),
        201,
    )
    return group


def close(lead, group, key):
    return require(
        write(
            lead,
            group + "/close-proposals",
            key,
            expected_roster_version=require(lead.get(group), 200)["version"],
        ),
        201,
    )


def remove(lead, guest, group, member, key):
    assert (
        write(
            lead,
            group + "/removals",
            key,
            basis="communication",
            target_id=member,
            reason="Documented violation",
            expected_period=require(guest.get(group), 200)["admission_id"],
        ).status_code
        == 204
    )


def unify(lead, path, reports, key):
    return offer(
        lead,
        path + "/governance",
        key,
        "merge_problem",
        {
            "retained_episode_id": reports[0],
            "duplicate_episode_id": reports[1],
            "reason": "The project confirmed one shared integration failure",
        },
    )


def test_two_live_rooms_require_lawful_resolution_and_keep_separate_history(settings):
    with ExitStack() as stack:
        app, path, (lead, one, two, observer), (_, a, b, c), reports = prepare(stack, settings)
        left = create(lead, one, path, reports[0], [a], "first")
        right = create(lead, two, path, reports[1], [b], "second")
        old = require(two.get(right), 200)["admission_id"]
        blocked = unify(lead, path, reports, "attempt")
        assert blocked["status"] == "blocked" and blocked["result_ref"] is None
        assert blocked["error_code"] == "invalid_problem_merge"
        public = observer.get(path + "/governance/proposals/" + blocked["proposal_id"])
        require(public, 200)
        for hidden in [left.split("/")[-1], right.split("/")[-1], old, "internal", "discussion"]:
            assert hidden not in public.text
        assert require(observer.get(path + "/discussions"), 200) == []
        request = close(lead, right, "close")
        require(ballot(lead, path, request, "agree"), 200)
        refused = require(ballot(two, path, request, "no", "refuse"), 200)
        assert unify(lead, path, reports, "before-all")["status"] == "blocked"
        require(ballot(two, path, refused, "now-yes"), 200)
        assert require(two.get(right), 200)["status"] == "archived"
        pending = invite(lead, two, path, reports[1], [b], "revive", reopen=True)
        result = unify(lead, path, reports, "after-all")
        assert result["status"] == "accepted" and result["result_ref"] == reports[0]
        assert unify(lead, path, reports, "after-all") == result
        assert ballot(two, path, pending, "late").status_code == 409
        assert require(two.get(right), 200)["admission_id"] == old
        assert (
            require(two.get(right + "/messages"), 200)["messages"][0]["body"] == "second-internal"
        )
        assert require(one.get(left + "/messages"), 200)["messages"][0]["body"] == "first-internal"
        assert one.get(right).status_code == two.get(left).status_code == 404
        before = require(observer.get(path + "/discussion-proposals"), 200)
        require(
            write(
                two,
                path + "/discussion-reopen-proposals",
                "another",
                problem_id=reports[1],
                invitee_ids=[c],
                intent="propose_and_join",
            ),
            202,
        )
        assert require(observer.get(path + "/discussion-proposals"), 200) == before
        with app.state.auth.database.transaction() as repo:
            assert repo.connection.execute("SELECT count(*) FROM problem_merges").fetchone()[0] == 1
            assert (
                repo.connection.execute(
                    "SELECT sum(expressed_dissent) FROM discussion_ballots WHERE proposal_id=?",
                    (request["id"],),
                ).fetchone()[0]
                == 1
            )


def test_preexisting_admission_cannot_override_exclusion_or_late_objection(settings):
    with ExitStack() as stack:
        _, path, (lead, one, two, observer), (_, a, b, c), reports = prepare(stack, settings)
        left = create(lead, one, path, reports[0], [a], "first")
        right = create(lead, one, path, reports[1], [a], "second")
        remove(lead, one, left, a, "exclude")
        require(ballot(lead, path, close(lead, left, "close"), "yes"), 200)
        assert unify(lead, path, reports, "unsafe")["status"] == "blocked"
        assert (
            write(
                one,
                right + "/departures",
                "leave",
                expected_period=require(one.get(right), 200)["admission_id"],
            ).status_code
            == 204
        )
        current = require(lead.get(right), 200)
        require(
            write(
                lead,
                right + "/invitations",
                "fresh",
                member_id=a,
                expected_roster_version=current["version"],
            ),
            202,
        )
        invitation = next(
            p for p in require(one.get(path + "/discussion-proposals"), 200) if p["kind"] == "join"
        )
        assert unify(lead, path, reports, "safe")["status"] == "accepted"
        assert ballot(one, path, invitation, "replay").status_code == 404
        assert require(one.get(path + "/discussion-proposals"), 200) == []
        assert (
            write(
                lead,
                right + "/invitations",
                "another",
                member_id=a,
                expected_roster_version=current["version"],
            ).status_code
            == 409
        )
        pending = close(lead, right, "pending")
        dispute = require(one.get(path + "/discussion-disputes"), 200)[0]
        action = path + "/discussion-disputes/" + dispute["dispute_id"] + "/actions"
        outcome = require(
            write(
                one,
                action,
                "object",
                action="object",
                expected_version=dispute["version"],
                reason="Private statement from former participant",
            ),
            200,
        )
        assert outcome["hold"] and require(lead.get(right), 200)["hold"]
        assert ballot(lead, path, pending, "stale").status_code == 409
        assert require(observer.get(path + "/discussion-disputes"), 200) == []
        assert "Private statement" not in json.dumps(require(lead.get(right), 200))
        assert one.get(right + "/messages").status_code == 404
        assert require(two.get(path + "/discussions"), 200) == []


def test_merge_and_reopen_serialize_on_current_groups(settings):
    with ExitStack() as stack:
        app, path, (lead, one, two, _), (_, a, b, _), reports = prepare(stack, settings)
        left = create(lead, one, path, reports[0], [a], "first")
        right = create(lead, two, path, reports[1], [b], "second")
        request = close(lead, right, "close")
        for client in (lead, two):
            require(ballot(client, path, request, "yes"), 200)
        pending = invite(lead, two, path, reports[1], [b], "revive", reopen=True)
        race = Barrier(2)

        def run(fn, *args):
            race.wait(timeout=10)
            return fn(*args)

        with ThreadPoolExecutor(max_workers=2) as pool:
            merge = pool.submit(run, unify, lead, path, reports, "attempt")
            reopen = pool.submit(run, ballot, two, path, pending, "vote")
            result, reply = merge.result(timeout=15), reopen.result(timeout=15)
        assert (result["status"], reply.status_code) in {("accepted", 409), ("blocked", 200)}
        assert require(one.get(left), 200)["status"] == "active"
        with app.state.auth.database.transaction() as repo:
            assert not repo.connection.execute(
                """SELECT i.canonical_id FROM problem_identity i
                   JOIN discussions g ON g.issue_id=i.id
                   WHERE g.state='active' GROUP BY i.canonical_id HAVING count(*)>1"""
            ).fetchall()


def test_related_hold_stops_reworded_report_on_linked_task_without_disclosing_the_room(settings):
    with ExitStack() as stack:
        app, path, (lead, one, two, observer), (_, a, b, _), reports = prepare(stack, settings)
        left = create(lead, one, path, reports[0], [a], "first")
        close(lead, left, "hold")
        remove(lead, one, left, a, "exclude")
        assert require(lead.get(left), 200)["hold"]
        inbox = path + "/discussion-proposals"
        for index, issue in enumerate(reports):
            reply = require(
                write(
                    observer,
                    inbox,
                    f"copy-{index}",
                    problem_id=issue,
                    invitee_ids=[b],
                    intent="propose_and_join",
                ),
                202,
            )
            assert reply["status"] == "received" and set(reply) == {"status", "request_ref"}
        assert require(two.get(inbox), 200) == require(observer.get(inbox), 200) == []
        assert unify(lead, path, reports, "merge-held")["status"] == "accepted"
        assert require(lead.get(left), 200)["hold"]
        assert observer.get(left).status_code == 404
        with app.state.auth.database.transaction() as repo:
            assert repo.connection.execute("SELECT count(*) FROM discussions").fetchone()[0] == 1
