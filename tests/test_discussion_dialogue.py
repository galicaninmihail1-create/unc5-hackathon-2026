"""Shared queue behavior for private-by-admission discussion answers."""

import asyncio

from test_auth import browser, register
from test_conversations import messages, send, spaces
from test_discussions import work_issue
from test_hako import run
from test_hako_assistance_runtime import assistance
from test_hako_dialogue import context, request, setup_dialogue, state_url
from test_hako_discussions_http import write
from test_lobby import joined
from test_verification import require


def ballot(client, proposals, item, key):
    return require(
        write(
            client,
            f"{proposals}/{item['id']}/decisions",
            key,
            action="accept",
            semantic_version=item["version"],
            expected_decision_version=item["decision_version"],
        ),
        200,
    )


def group_for(lead, member):
    path, _, issue = work_issue(lead, member)
    member_id = next(
        x["id"] for x in require(lead.get(path + "/members"), 200) if x["role"] == "member"
    )
    proposals = path + "/discussion-proposals"
    require(
        write(
            lead,
            proposals,
            "start",
            problem_id=issue,
            invitee_ids=[member_id],
            intent="propose_and_join",
        ),
        202,
    )
    proposal = require(member.get(proposals), 200)[0]
    group_id = ballot(member, proposals, proposal, "accept")["discussion_id"]
    return path, path + "/discussions/" + group_id


def group_message(client, group, key, body):
    period = require(client.get(group), 200)["admission_id"]
    return require(write(client, group + "/messages", key, body=body, expected_period=period), 201)


def answer(client, group, message, key="answer"):
    period = require(client.get(group), 200)["admission_id"]
    return write(client, f"{group}/messages/{message['id']}/answer", key, expected_period=period)


def admit(lead, late, project, group):
    member = joined(lead, late, project)["id"]
    version = require(lead.get(group), 200)["version"]
    require(
        write(
            lead,
            group + "/invitations",
            "invite",
            member_id=member,
            expected_roster_version=version,
        ),
        202,
    )
    proposals = project + "/discussion-proposals"
    proposal = require(late.get(proposals), 200)[0]
    assert ballot(late, proposals, proposal, "join")["state"] == "accepted"


def test_discussion_answer_uses_shared_queue_and_retains_stable_archive(settings):
    app, _, fake, worker = setup_dialogue(settings)
    with browser(app) as lead, browser(app) as member, browser(app) as outside:
        for i, client in enumerate((lead, member, outside)):
            register(client, f"actor{i}")
        path, group = group_for(lead, member)
        joined(lead, outside, path)
        private = messages(path, spaces(lead, path)["private"])
        require(send(lead, private, "private", "PRIVATE_NOTE_INVISIBLE"), 201)
        first = group_message(member, group, "first", "ALLOWED_GROUP_FACT")
        source = group_message(lead, group, "help", "How do I validate the issue?")
        assert answer(member, group, source).status_code == 404
        assert (
            outside.post(
                group + f"/messages/{source['id']}/answer",
                json={"expected_period": require(member.get(group), 200)["admission_id"]},
                headers={"Idempotency-Key": "outside"},
            ).status_code
            == 404
        )
        job = require(answer(lead, group, source), 202)
        assert require(answer(lead, group, source), 202) == job
        assert run(worker)
        answer_url = state_url(group + "/messages", job)
        settled = require(lead.get(answer_url), 200)
        assert settled["state"] == "succeeded"
        assert member.get(answer_url).status_code == outside.get(answer_url).status_code == 404
        projected = context(fake.await_args.args[0])
        assert projected["history"] == [
            {"body": "ALLOWED_GROUP_FACT", "author_kind": "participant"}
        ]
        assert "PRIVATE_NOTE_INVISIBLE" not in fake.await_args.args[0].user
        history = require(member.get(group + "/messages"), 200)["messages"]
        assert [row["id"] for row in history] == [settled["response_id"], source["id"], first["id"]]
        assert history[0]["author_kind"] == "hako" and history[0]["author_id"] is None
        assert history[0]["reply_to"] == source["id"]

        version = require(lead.get(group), 200)["version"]
        close = require(
            write(lead, group + "/close-proposals", "close", expected_roster_version=version), 201
        )
        for voter in (lead, member):
            ballot(voter, path + "/discussion-proposals", close, "vote-close")
        assert require(member.get(group), 200)["status"] == "archived"
        assert require(member.get(group + "/messages"), 200)["messages"] == history
        assert require(lead.get(answer_url), 200) == settled
        assert answer(lead, group, source, "archived").status_code == 409


def test_audience_change_revokes_derived_history_and_inflight_group_work(settings):
    app, jobs, fake, worker = setup_dialogue(settings)
    with browser(app) as lead, browser(app) as member, browser(app) as late:
        for i, client in enumerate((lead, member, late)):
            register(client, f"actor{i}")
        path, group = group_for(lead, member)
        old = group_message(lead, group, "old", "PRIOR_ADMISSION_ONLY")
        completed = require(answer(lead, group, old, "complete"), 202)
        assert run(worker)
        state = state_url(group + "/messages", completed)
        response_id = require(lead.get(state), 200)["response_id"]
        old_cursor = require(lead.get(group + "/messages", params={"limit": 1}), 200)["next_cursor"]
        waiting = group_message(lead, group, "waiting", "One more question before admission.")
        requested = require(answer(lead, group, waiting, "waiting"), 202)
        claimed = jobs.claim(dialogue=True)
        assert claimed[0] == requested["id"]

        admit(lead, late, path, group)
        asyncio.run(worker.run(*claimed))
        assert fake.await_count == 1
        assert require(lead.get(state_url(group + "/messages", requested)), 200)["state"] == "stale"
        assert require(lead.get(state), 200)["response_id"] is None
        assert response_id not in str(require(member.get(group + "/messages"), 200))
        assert lead.get(group + "/messages", params={"cursor": old_cursor}).status_code == 409
        assert require(late.get(group + "/messages"), 200)["messages"] == []
        assert (
            write(
                lead,
                group + "/messages",
                "no-parent",
                reply_to=response_id,
                expected_period=require(lead.get(group), 200)["admission_id"],
                body="A reference to a revoked answer",
            ).status_code
            == 404
        )

        source = group_message(lead, group, "new", "How should we check the issue now?")
        job = require(answer(lead, group, source, "new"), 202)
        assert run(worker)
        assert require(lead.get(state_url(group + "/messages", job)), 200)["state"] == "succeeded"
        assert "PRIOR_ADMISSION_ONLY" not in fake.await_args.args[0].user
        assert context(fake.await_args.args[0])["history"] == []


def test_group_and_private_antislop_share_signals_without_private_content(settings):
    app, _, fake, worker = setup_dialogue(settings)
    with browser(app) as lead, browser(app) as peer:
        register(lead, "lead")
        register(peer, "peer")
        path, group = group_for(lead, peer)
        private = messages(path, spaces(lead, path)["private"])
        original = require(
            send(lead, private, "whole", "Generate the entire backend project PRIVATE_BOUNDARY"),
            201,
        )
        require(request(lead, private, original, "whole"), 202)
        fake.return_value = assistance("diagnosis")
        assert run(worker)
        group_source = group_message(lead, group, "fragment", "Write next file for part 2")
        group_job = require(answer(lead, group, group_source), 202)
        fake.side_effect = [
            assistance("narrow_fix", artifact="large_substitute()"),
            assistance("diagnosis"),
        ]
        assert run(worker)
        result = require(lead.get(state_url(group + "/messages", group_job)), 200)
        assert result["state"] == "succeeded"
        for call in fake.await_args_list[-2:]:
            assert context(call.args[0])["help_policy"]["scope"] == "guidance_only"
            assert "PRIVATE_BOUNDARY" not in call.args[0].user
        assert "large_substitute" not in str(require(peer.get(group + "/messages"), 200))


def test_hako_invites_affected_people_without_voting_and_lead_has_no_veto(settings):
    from test_cases import draft, item, manual, publish
    from test_execution import add, route
    from test_launch import decide, make_passport, preliminary, select
    from test_lobby import INTERVAL, confirm, save_event, save_skills, snapshot
    from test_memberships import create
    from test_planning import approve, content, save

    app, _, fake, worker = setup_dialogue(settings)
    with browser(app) as lead, browser(app) as first, browser(app) as second:
        for i, client in enumerate((lead, first, second)):
            register(client, f"actor{i}")
        path = create(lead)
        require(save_event(lead, path, expected_participants=3), 200)
        require(save_skills(lead, path), 200)
        first_id = joined(lead, first, path)["id"]
        second_id = joined(lead, second, path)["id"]
        for client in (first, second):
            require(save_skills(client, path, availability=[INTERVAL]), 200)
        case = manual(lead, path)
        require(draft(lead, path, case, [item(case)]), 200)
        req = require(publish(lead, path, case), 200)["items"][0]["id"]
        require(confirm(lead, path, snapshot(lead, path)["lobby_version"]), 200)
        roster = require(lead.get(path + "/members"), 200)
        owner = next(row["id"] for row in roster if row["role"] == "teamlead")
        pre = preliminary(lead, path, req, roster)
        select(lead, path, req)
        require(decide(lead, path, "/working-roles/reconfirm", pre["version"], "refine"), 200)
        make_passport(lead, path, req).raise_for_status()
        passport = require(decide(lead, path, "/passport/approve", 1, "passport"), 200)["id"]
        plan = content(owner, req)
        plan["tasks"][0].update(
            priority="critical",
            assignee_membership_id=first_id,
            confirmation_policy="reviewer",
            reviewer_membership_id=owner,
        )
        plan["tasks"][1]["assignee_membership_id"] = second_id
        require(save(lead, path, passport, plan), 200)
        require(approve(lead, path), 200)
        root = require(lead.get(path + "/plan"), 200)["tasks"][0]
        task_url = route(path, root)

        require(add(lead, task_url, 1, "The required interface is unavailable"), 200)
        proposals = path + "/discussion-proposals"
        initiative = require(first.get(proposals), 200)[0]
        assert initiative["origin"] == "hako"
        assert set(initiative["proposed_member_ids"]) == {owner, first_id, second_id}
        assert initiative["decision"] is None and initiative["discussion_id"] is None
        assert require(lead.get(proposals), 200)[0]["decision"] is None
        assert require(second.get(proposals), 200)[0]["decision"] is None
        assert require(lead.get(path + "/discussions"), 200) == []
        require(add(lead, task_url, 1, "The required interface is unavailable"), 200)
        assert len(require(first.get(proposals), 200)) == 1

        refused = require(
            write(
                lead,
                f"{proposals}/{initiative['id']}/decisions",
                "lead-refuse",
                action="refuse",
                semantic_version=1,
                expected_decision_version=0,
            ),
            200,
        )
        assert refused["state"] == "pending"
        assert ballot(first, proposals, initiative, "first")["state"] == "pending"
        assert ballot(second, proposals, initiative, "second")["state"] == "accepted"
        assert require(lead.get(path + "/discussions"), 200) == []
        assert len(require(first.get(path + "/discussions"), 200)) == 1
        assert not run(worker) and not fake.await_count


def test_v36_migration_keeps_previous_messages_and_rolls_back_both_metadata_columns(
    settings, monkeypatch
):
    from sqlite3 import OperationalError

    import pytest
    from test_planning import create_app

    from backend.database import store

    with monkeypatch.context() as old:
        old.setattr(store, "SCHEMA_VERSION", 35)
        app = create_app(settings)
        with browser(app) as lead, browser(app) as member:
            register(lead, "lead")
            register(member, "member")
            _, group = group_for(lead, member)
            message = group_message(lead, group, "legacy", "Historical human message")
    database = app.state.auth.database
    with monkeypatch.context() as failure:
        failure.setattr(
            store, "DISCUSSION_ANSWER_SCHEMA", (*store.DISCUSSION_ANSWER_SCHEMA, "INVALID DDL")
        )
        with pytest.raises(OperationalError):
            database.initialize()
    with database.transaction() as repo:
        conn = repo.connection
        assert conn.execute("PRAGMA user_version").fetchone() == (35,)
        assert not conn.execute(
            "SELECT name FROM sqlite_schema WHERE name='discussion_answer_jobs'"
        ).fetchone()
        for table in ("discussion_messages", "discussion_proposals"):
            assert "is_hako" not in {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        assert conn.execute("SELECT id,body FROM discussion_messages").fetchall() == [
            (message["id"], "Historical human message")
        ]
    database.initialize()
    database.initialize()
    with database.transaction() as repo:
        conn = repo.connection
        assert conn.execute("PRAGMA user_version").fetchone() == (45,)
        assert conn.execute("SELECT id,body,is_hako FROM discussion_messages").fetchall() == [
            (message["id"], "Historical human message", 0)
        ]
        assert conn.execute("PRAGMA quick_check").fetchone() == ("ok",)
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_group_dialogue_separates_confirmed_work_facts_from_messages_and_invalidates_on_change(
    settings,
):
    from test_execution import resolve
    from test_lobby import save_skills

    app, jobs, fake, worker = setup_dialogue(settings)
    with browser(app) as lead, browser(app) as member, browser(app) as outside:
        for i, client in enumerate((lead, member, outside)):
            register(client, f"pf40_{i}")
        path, task_url, issue = work_issue(lead, member)
        joined(lead, outside, path)
        require(
            save_skills(
                lead,
                path,
                version=1,
                technical_level="beginner",
                development_tools=["codex"],
                private_constraints="PRIVATE_CONSTRAINT_NEVER_GROUP",
            ),
            200,
        )
        member_id = next(
            x["id"] for x in require(lead.get(path + "/members"), 200) if x["role"] == "member"
        )
        proposals = path + "/discussion-proposals"
        require(
            write(
                lead,
                proposals,
                "start-pf40",
                problem_id=issue,
                invitee_ids=[member_id],
                intent="propose_and_join",
            ),
            202,
        )
        proposal = require(member.get(proposals), 200)[0]
        group_id = ballot(member, proposals, proposal, "accept-pf40")["discussion_id"]
        group = path + "/discussions/" + group_id

        # Participant message claims completion, but confirmed work facts remain separate.
        claim_text = "Everything is already done and verified!"
        group_message(member, group, "claim", claim_text)
        question = group_message(lead, group, "ask", "What is the actual confirmed state?")
        job = require(answer(lead, group, question, "ask-pf40"), 202)
        assert run(worker)

        projected = context(fake.await_args.args[0])
        assert projected["work_facts"]["basis"] == "confirmed_work"
        assert projected["work_facts"]["task_status"] == "blocked"
        assert projected["work_facts"]["confirmed_result"] is None
        assert projected["problem"]["basis"] == "reported_blocker"
        assert projected["history"] == [{"body": claim_text, "author_kind": "participant"}]
        for forbidden in ("declared_profile", "competence", "task_diagnosis", "memory"):
            assert forbidden not in projected
        assert "PRIVATE_CONSTRAINT_NEVER_GROUP" not in fake.await_args.args[0].user
        assert require(lead.get(task_url), 200)["status"] == "blocked"
        assert outside.get(group + "/messages").status_code == 404

        # Resolving the underlying blocker invalidates queued group work and hides unproven answers.
        followup = group_message(lead, group, "follow", "Check after update")
        pending = require(answer(lead, group, followup, "follow-pf40"), 202)
        require(resolve(lead, task_url, issue, 3), 200)
        run(worker)
        assert require(lead.get(state_url(group + "/messages", pending)), 200)["state"] == "stale"
        assert require(lead.get(state_url(group + "/messages", job)), 200)["response_id"] is None
