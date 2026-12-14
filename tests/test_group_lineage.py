"""An audience is a set of current admission periods, never all project members."""

from contextlib import ExitStack
from uuid import uuid4

import pytest
from test_auth import browser, register
from test_conversations import messages, send, spaces
from test_discussion_dialogue import admit, answer, group_for, group_message
from test_hako import run
from test_hako_dialogue import context, setup_dialogue, state_url
from test_hako_discussions_http import write
from test_lobby import joined
from test_problem_conflict import ballot, close
from test_sync import feed, snapshot, watch
from test_verification import require


def arrange(stack, settings):
    app, jobs, fake, worker = setup_dialogue(settings)
    clients = [stack.enter_context(browser(app)) for _ in range(3)]
    for i, c in enumerate(clients):
        register(c, f"person{i}")
    lead, member, outside = clients
    path, group = group_for(lead, member)
    people = {r["role"]: r["id"] for r in require(lead.get(path + "/members"), 200)}
    return app, jobs, fake, worker, path, group, clients, [people["teamlead"], people["member"]]


def share(author, path, group, ids, *, purpose="summary", key="grant"):
    private = messages(path, spaces(author, path)["private"])
    source = require(send(author, private, "secret-note", "NEIGHBOUR🧪é🔏private end"), 201)
    data = dict(
        source_id=source["id"],
        start=9,
        end=12,
        selected="🧪é🔏",
        expected_roster_version=require(author.get(group), 200)["version"],
        purpose=purpose,
        recipient_ids=ids,
        explicit_authorization=True,
    )
    grant = require(write(author, group + "/excerpts", key, **data), 201)["id"]
    return grant, data


def request(client, group, question, grants, key="ask"):
    return write(
        client,
        f"{group}/messages/{question['id']}/summary-answer",
        key,
        expected_period=require(client.get(group), 200)["admission_id"],
        excerpt_ids=grants,
    )


def revoke(author, path, grant):
    assert (
        write(
            author,
            path + "/shared-excerpts/" + grant + "/revocations",
            "revoke",
            expected_version=1,
        ).status_code
        == 204
    )


def result(client, group, ids, key, source, previous=None):
    return write(
        client,
        group + "/results",
        key,
        recipient_ids=ids,
        supersedes=previous,
        expected_roster_version=require(client.get(group), 200)["version"],
        sources=[{"kind": "message", "id": source}],
        body="Derived " + key,
    )


def test_quote_summary_and_amended_archive_follow_all_sources_and_revoke_transitively(settings):
    with ExitStack() as stack:
        app, _, fake, worker, path, group, (lead, member, outside), ids = arrange(stack, settings)
        joined(lead, outside, path)
        cursor = snapshot(outside, path)["cursor"]
        baseline = watch(outside, path)
        grant, inputs = share(member, path, group, ids)
        assert require(lead.get(group + "/excerpts"), 200) == [
            {"id": grant, "body": "🧪é🔏", "purpose": "summary"}
        ]
        assert write(lead, group + "/excerpts", "theft", **inputs).status_code == 404
        assert (
            write(
                member, group + "/excerpts", "text", **(inputs | {"selected": "🧪e\u0301🔏"})
            ).status_code
            == 409
        )
        source = group_message(lead, group, "q", "Summarize the shared facts")
        job = require(request(lead, group, source, [grant]), 202)
        assert run(worker)
        projection = context(fake.await_args.args[0])
        assert projection["summary"]["authorized_excerpts"] == ["🧪é🔏"]
        for private in ["NEIGHBOUR", "private end", inputs["source_id"], grant, *ids]:
            assert private not in str(projection)
        state = state_url(group + "/messages", job)
        response = require(lead.get(state), 200)["response_id"]
        assert response
        visible = require(lead.get(group + "/messages", params={"limit": 1}), 200)
        assert visible["messages"][0]["id"] == response and visible["next_cursor"]
        first = require(result(member, group, ids, "first", response), 201)
        close_request = close(lead, group, "close")
        for client in (lead, member):
            require(ballot(client, path, close_request, "vote"), 200)
        assert require(member.get(group), 200)["status"] == "archived"
        amended = require(result(lead, group, ids, "fix", source["id"], first["id"]), 201)
        assert result(lead, group, ids, "conflict", source["id"], first["id"]).status_code == 409
        assert require(member.get(group + "/results"), 200) == [amended, first]
        assert member.get(group + "/introduction").status_code == 404
        revoke(member, path, grant)
        assert write(member, group + "/excerpts", "grant", **inputs).status_code == 404
        for reader in (lead, member):
            assert require(reader.get(group + "/excerpts"), 200) == []
            assert require(reader.get(group + "/results"), 200) == []
            assert (
                require(reader.get(group + "/messages"), 200)["messages"][0]["id"] == source["id"]
            )
            for item in (first, amended):
                hidden = reader.get(group + "/results/" + item["id"])
                absent = reader.get(group + "/results/" + str(uuid4()))
                assert (
                    hidden.status_code == absent.status_code == 404
                    and hidden.json() == absent.json()
                )
        assert require(lead.get(state), 200)["response_id"] is None
        assert (
            outside.get(group + "/results").status_code
            == outside.get(group + "/excerpts").status_code
            == 404
        )
        assert feed(outside, path, cursor)["events"] == []
        assert watch(outside, path) == baseline
        with app.state.auth.database.transaction() as repo:
            assert repo.connection.execute(
                "SELECT id FROM discussion_messages WHERE is_hako=1"
            ).fetchone() == (response,)


@pytest.mark.parametrize("stage", ["prepared", "reserved", "sent", "published"])
def test_excerpt_revocation_denies_later_dispatch_and_publication(settings, stage):
    with ExitStack() as stack:
        _, jobs, fake, worker, path, group, (lead, member, outside), ids = arrange(stack, settings)
        grant, _ = share(member, path, group, ids)
        source = group_message(lead, group, "q", "Summarize our decision")
        job = require(request(lead, group, source, [grant]), 202)
        claimed = jobs.claim(dialogue=True)
        assert claimed[0] == job["id"]
        prepared = jobs.context(*claimed)
        assert "🧪é🔏" in prepared.text
        if stage == "prepared":
            revoke(member, path, grant)
            assert jobs.reserve(*claimed, False, prepared=prepared) is None
        else:
            call = jobs.reserve(*claimed, False, prepared=prepared)
            assert call
            if stage == "reserved":
                revoke(member, path, grant)
            assert jobs.authorize_dispatch(*claimed, call, prepared, repair=False, local=True) is (
                stage != "reserved"
            )
            if stage == "sent":
                revoke(member, path, grant)
            assert jobs.complete(*claimed, prepared=prepared, result={"body": "Local summary"}) is (
                stage == "published"
            )
            if stage == "published":
                revoke(member, path, grant)
        assert fake.await_count == 0
        assert not run(worker)
        assert require(lead.get(state_url(group + "/messages", job)), 200)["state"] == "stale"
        assert "Local summary" not in member.get(group + "/messages").text
        again, _ = share(member, path, group, ids, key="new-grant")
        assert again != grant
        assert require(lead.get(state_url(group + "/messages", job)), 200)["response_id"] is None


@pytest.mark.parametrize(
    "mutation", ["no_sources", "no_audience", "body", "no_proof", "unbound_question"]
)
def test_unproven_answers_are_hidden_from_pages_parents_results_replay_and_jobs(settings, mutation):
    with ExitStack() as stack:
        app, _, _, worker, path, group, (lead, member, _), ids = arrange(stack, settings)
        source = group_message(lead, group, "source", "How do we test an integration?")
        job = require(answer(lead, group, source), 202)
        assert run(worker)
        address = state_url(group + "/messages", job)
        response = require(lead.get(address), 200)["response_id"]
        summary = require(result(member, group, ids, "derived", response), 201)
        require(
            write(
                member,
                group + "/messages",
                "linked",
                reply_to=response,
                expected_period=require(member.get(group), 200)["admission_id"],
                body="Human update",
            ),
            201,
        )
        cursor = require(lead.get(group + "/messages", params={"limit": 2}), 200)["next_cursor"]
        assert cursor
        with app.state.auth.database.transaction(write=True) as repo:
            conn = repo.connection
            if mutation == "body":
                conn.execute(
                    "UPDATE discussion_messages SET body='Changed' WHERE id=?", (source["id"],)
                )
            else:
                key = {
                    "no_sources": "source_ids",
                    "no_audience": "period_ids",
                    "no_proof": "proof",
                    "unbound_question": "period_id",
                }[mutation]
                conn.execute(
                    "UPDATE ai_jobs SET input=json_remove(input,?) WHERE id=?",
                    ("$.group_basis." + key, job["id"]),
                )
        current = require(member.get(group + "/messages"), 200)
        assert response not in str(current) and current["messages"][0]["reply_to"] is None
        assert lead.get(group + "/messages", params={"cursor": cursor}).status_code == 409
        assert member.get(group + "/results/" + summary["id"]).status_code == 404
        assert require(member.get(group + "/results"), 200) == []
        if mutation == "unbound_question":
            assert lead.get(address).status_code == 404
        else:
            assert require(lead.get(address), 200)["response_id"] is None


def test_onboarding_uses_only_permitted_work_and_rejects_another_purpose_or_audience(settings):
    with ExitStack() as stack:
        _, _, fake, worker, path, group, (lead, member, late), ids = arrange(stack, settings)
        original = group_message(lead, group, "old", "CLOSED_WORK_FACT")
        summary = require(result(member, group, ids, "closed", original["id"]), 201)
        grant, _ = share(member, path, group, ids)
        display, _ = share(member, path, group, ids, key="display", purpose="display")
        request1 = group_message(lead, group, "question", "What can we agree on?")
        assert request(lead, group, request1, [display]).status_code == 404
        assert late.get(group + "/introduction").status_code == 404
        admit(lead, late, path, group)
        intro = require(late.get(group + "/introduction"), 200)
        assert intro["task_title"] and intro["problem"]
        assert all(
            marker not in str(intro) for marker in ("CLOSED_WORK_FACT", original["id"], "🧪é🔏")
        )
        assert (
            require(late.get(group + "/excerpts"), 200)
            == require(late.get(group + "/results"), 200)
            == []
        )
        assert late.get(group + "/results/" + summary["id"]).status_code == 404
        question = group_message(lead, group, "new", "Can we summarize?")
        for fragment in (grant, str(uuid4())):
            assert request(lead, group, question, [fragment]).status_code == 404
        assert not run(worker) and not fake.await_count


def test_outside_projection_never_changes_on_moderation_and_group_work(settings, monkeypatch):
    from test_problem_conflict import remove

    from backend.services import sync_feed

    instant = sync_feed.stamp()
    monkeypatch.setattr(sync_feed, "stamp", lambda: instant)
    with ExitStack() as stack:
        _, _, _, worker, path, group, (lead, member, outside), ids = arrange(stack, settings)
        joined(lead, outside, path)

        def channels():
            return [
                require(outside.get(path + "/" + route), 200)
                for route in (
                    "jobs",
                    "decisions",
                    "work-state",
                    "discussions",
                    "discussion-proposals",
                    "discussion-disputes",
                    "governance/proposals",
                )
            ] + [watch(outside, path)]

        before = channels()
        initial = snapshot(outside, path)
        grant, _ = share(member, path, group, ids)
        source = group_message(lead, group, "q", "Confidential meeting")
        job = require(request(lead, group, source, [grant]), 202)
        assert run(worker)
        assert outside.get(path + "/jobs/" + job["id"]).status_code == 404
        assert outside.get(state_url(group + "/messages", job)).status_code == 404
        close(lead, group, "end")
        remove(lead, member, group, ids[1], "remove")
        assert member.get(group + "/excerpts/" + grant).status_code == 404
        assert require(lead.get(group + "/excerpts"), 200) == []
        assert channels() == before
        assert snapshot(outside, path) == initial
        assert feed(outside, path, initial["cursor"])["events"] == []
        for endpoint in ("/introduction", "/members", "/results", "/excerpts", "/messages"):
            hidden = outside.get(group + endpoint)
            absent = outside.get(path + "/discussions/" + str(uuid4()) + endpoint)
            assert hidden.status_code == absent.status_code == 404
            assert hidden.json() == absent.json()


def test_archive_reviewer_not_reactivated_by_another_human_round(settings):
    from test_problem_conflict import invite

    with ExitStack() as stack:
        _, _, _, worker, path, group, (lead, member, late), ids = arrange(stack, settings)
        allowed = group_message(lead, group, "q", "Prior permitted evidence")
        source = require(result(lead, group, ids, "old", allowed["id"]), 201)
        close_request = close(lead, group, "close")
        for client in (lead, member):
            require(ballot(client, path, close_request, "vote"), 200)
        archive = require(member.get(group), 200)
        late_id = joined(lead, late, path)["id"]
        renewal = invite(lead, late, path, archive["problem_id"], [late_id], "open", reopen=True)
        assert require(ballot(late, path, renewal, "new"), 200)["state"] == "accepted"
        update = group_message(lead, group, "new", "New cohort evidence")
        cursor = snapshot(member, path)["cursor"]
        require(answer(lead, group, update), 202)
        assert run(worker)
        events = feed(member, path, cursor)["events"]
        assert require(member.get(group), 200) == archive
        assert require(member.get(group + "/results"), 200) == [source]
        assert member.get(group + "/introduction").status_code == 404
        again = close(lead, group, "close2")
        for client in (lead, late):
            require(ballot(client, path, again, "vote2"), 200)
        assert require(member.get(group), 200) == archive
        assert result(lead, group, ids, "no-mixing", allowed["id"], source["id"]).status_code == 404
        assert update["id"] not in str(require(member.get(group + "/messages"), 200))
        assert require(late.get(group + "/results"), 200) == []
        assert (
            result(late, group, [late_id], "rewrite", update["id"], source["id"]).status_code == 404
        )
        assert (
            write(
                lead,
                group + "/removals",
                "archive-deny",
                target_id=ids[1],
                basis="safety",
                expected_period=archive["admission_id"],
                reason="Cannot rewrite a closed roster",
            ).status_code
            == 404
        )

        renewal = invite(lead, member, path, archive["problem_id"], [ids[1]], "third", reopen=True)
        assert require(ballot(member, path, renewal, "third"), 200)["state"] == "accepted"
        current = require(member.get(group), 200)
        assert not require(member.get(group + "/messages"), 200)["messages"]
        assert current["admission_id"] != archive["admission_id"]
        assert not require(member.get(group + "/results"), 200)
        assert not events
        fresh = group_message(member, group, "now", "Fresh")
        assert [m["id"] for m in require(member.get(group + "/messages"), 200)["messages"]] == [
            fresh["id"]
        ]
