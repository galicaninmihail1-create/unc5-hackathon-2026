"""Through the real offline worker, never granting access to a practice from a role."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from threading import Barrier

from test_auth import browser, register
from test_conversations import get_history, messages, require, send, spaces
from test_execution import decision, materialize, route
from test_governance import command, offer
from test_hako import run
from test_hako_assistance_runtime import guided, reply, response_body
from test_hako_dialogue import context, setup_dialogue, state_url
from test_lobby import joined
from test_package_handoffs import confirm
from test_results import reviewer_plan
from test_technical import create_technical_context


def clients(stack, app):
    people = [stack.enter_context(browser(app)) for _ in range(4)]
    identities = [register(client, f"party{i}").json()["id"] for i, client in enumerate(people)]
    lead, member, other, mentor = people
    path, _, (task, child) = materialize(
        lead, member=member, mentor=mentor, change=reviewer_plan(lead, identities[1])
    )
    joined(lead, other, path)
    return path, task, child, people


def begin(client, path, scope):
    readiness = require(client.get(path + "/defense"))
    return require(
        command(
            client,
            path + "/defense/practice",
            "practice-" + scope,
            scope=scope,
            expected_basis=readiness["basis"],
            explicit_consent=True,
        ),
        201,
    )


def answer(client, url, source, state, key, index=None):
    return guided(
        client,
        url,
        source,
        key,
        purpose="defense_review",
        practice_id=state["session_id"],
        question_index=state["question_index"] if index is None else index,
    )


def review(ask=True, ref=None, extra=None):
    data = {
        "finding": "gap" if ask else "supported",
        "source_id": ref,
        "observation": "Нужно отделить предложение от демонстрации."
        if ask
        else "Есть указание на проверку.",
        "revision": "Свяжите результат с наблюдаемым действием.",
        "follow_up": "Каким действием пользователь проверит результат?" if ask else None,
    }
    return reply(
        "Сопоставьте с актуальным основанием.",
        assistance={
            "kind": "diagnosis",
            "steps": ["Покажите проверяемый вход."],
            "check": "Повторите шаг вручную.",
        },
        defense_feedback=data | (extra or {}),
    )


def anchor(item):
    return next(v for k, v in item["prompts"][0].items() if k.endswith("_id") and v)


def test_one_turn_feedback_followup_then_new_topics_and_no_implicit_outcome(settings):
    app, jobs, fake, worker = setup_dialogue(settings)
    with browser(app) as lead, browser(app) as member:
        register(lead, "lead")
        person = register(member, "peer").json()["id"]
        path, _, (task, child) = materialize(
            lead, member=member, change=reviewer_plan(lead, person)
        )
        who = task["assignee_membership_id"]
        workspace, *_ = create_technical_context(
            lead, path, task["reviewer_membership_id"], who, child
        )
        result = confirm(lead, member, path, task)
        url = messages(path, spaces(lead, path)["private"])
        old = require(send(lead, url, "old", "PRIVATE_NOT_AN_ANSWER"), 201)
        practice = begin(lead, path, "private")
        session = path + "/defense/practice/" + practice["session_id"]
        before = require(lead.get(path + "/defense"))
        assert practice["phase"] == "awaiting_answer" and practice["turn"] == 0
        assert len(practice["prompts"]) == 1 and practice["question_index"] == 0
        assert practice["prompts"][0]["source_kind"] == "concept"
        assert lead.get(session).headers["cache-control"] == "no-store"
        assert answer(lead, url, old, practice, "old").status_code == 409
        source = require(send(lead, url, "one", "We have a solution."), 201)
        assert answer(lead, url, source, practice, "skip", 1).status_code == 409
        job = require(answer(lead, url, source, practice, "one"), 202)
        assert require(lead.get(session))["phase"] == "reviewing"
        assert require(answer(lead, url, source, practice, "one"), 202)["id"] == job["id"]
        early = require(send(lead, url, "early", "Answer sent too early"), 201)
        assert answer(lead, url, early, practice, "wrong").status_code == 409
        fake.side_effect = [review(ref="nonexistent"), review(ref=anchor(practice))]
        assert run(worker)
        assert fake.await_count == 2
        prompt = fake.await_args.args[0]
        assert "PRIVATE_NOT_AN_ANSWER" not in prompt.user
        assert context(prompt)["defense_question"]["concept"]["idea"]
        assert context(prompt)["defense_question"]["jury_prediction"] is False
        assert "Пробел" in response_body(lead, url, job)
        assert require(answer(lead, url, source, practice, "one"), 202)["state"] == "succeeded"
        updated = require(lead.get(session))
        assert updated["turn"] == 1 and updated["question_index"] == 0
        assert updated["clarification"] and updated["prompts"][0]["text"].startswith("Каким")
        assert updated["last_feedback_id"] == require(lead.get(state_url(url, job)))["response_id"]
        assert answer(lead, url, early, updated, "late").status_code == 409
        source = require(send(lead, url, "two", "Show the recorded verification step."), 201)
        job = require(answer(lead, url, source, updated, "two"), 202)
        fake.side_effect = None
        fake.return_value = review(False, anchor(updated))
        assert run(worker)
        follow = context(fake.await_args.args[0])["defense_question"]
        assert follow["previous_answer"] == "We have a solution."
        assert "Пробел" in follow["previous_feedback"]
        assert follow["question"]["text"] == updated["prompts"][0]["text"]
        assert response_body(lead, url, job)
        current = require(lead.get(session))
        assert current["question_index"] == 1 and current["turn"] == 2
        assert not current["clarification"]
        observed = set()
        while current["phase"] != "finished":
            step = current["turn"]
            assert 2 <= step <= 21 and len(current["prompts"]) == 1
            q = current["prompts"][0]
            key = "next-" + str(step)
            source = require(send(lead, url, key, "Покажу сохранённые доказательства."), 201)
            queued = require(answer(lead, url, source, current, key), 202)
            fake.return_value = review(False, anchor(current))
            assert run(worker) and response_body(lead, url, queued)
            data = context(fake.await_args.args[0])["defense_question"]
            assert "previous_answer" not in data
            if q["result_id"]:
                assert data["verified_result"]["result_id"] == result
                assert data["verified_result"]["checks"][0]["evidence_ids"]
                observed.add("evidence")
            if q["requirement_id"]:
                assert data["requirement"]["description"]
                observed.add("requirement")
            if q["source_kind"] == "technical":
                assert data["technical"]["revision_id"] == q["source_id"]
                if data["technical"]["kind"] == "workspace":
                    assert data["technical"]["revision_id"] == workspace["id"]
                    observed.add("architecture")
            if q["source_kind"] == "task":
                assert data["task"]["title"]
                observed.add("task")
            current = require(lead.get(session))
            assert current["turn"] == step + 1
        assert {"requirement", "evidence", "architecture", "task"} <= observed
        assert current["prompts"] == [] and current["question_index"] is None
        assert require(lead.get(path + "/defense")) == before
        with jobs.database.transaction() as repo:
            saved = repo.connection.execute(
                "SELECT snapshot FROM defense_records WHERE id=?", (current["session_id"],)
            ).fetchone()[0]
            assert "solution." not in saved and "Каким" not in saved


def test_private_practice_and_team_conversation_are_separate_for_all_roles(settings):
    app, _, fake, worker = setup_dialogue(settings)
    with ExitStack() as stack:
        path, _, _, (lead, member, other, mentor) = clients(stack, app)
        mentor_id = next(
            x["id"] for x in require(lead.get(path + "/members")) if x["role"] == "mentor"
        )
        governance = path + "/governance"
        grant = offer(
            lead,
            governance,
            "advisor",
            "delegate",
            {
                "recipient_id": mentor_id,
                "scope": "team_mentor",
                "reason": "Read shared checks",
                "expires_at": (datetime.now(UTC) + timedelta(days=2)).isoformat(),
            },
        )
        grant_url = governance + "/delegations/" + grant["result_ref"]
        require(command(mentor, grant_url + "/accept", "accept", expected_version=1))
        assert mentor.get(path + "/defense/audit").status_code == 200
        private = begin(member, path, "private")
        team = begin(member, path, "team")
        private_url = messages(path, spaces(member, path)["private"])
        team_url = messages(path, spaces(member, path)["team"])
        personal = path + "/defense/practice/" + private["session_id"]
        shared = path + "/defense/practice/" + team["session_id"]
        src = require(send(member, private_url, "one", "PRIVATE_GAP"), 201)
        job = require(answer(member, private_url, src, private, "one"), 202)
        fake.return_value = review(ref=anchor(private), extra={"observation": "PERSONAL_WEAKNESS"})
        assert run(worker) and "PERSONAL_WEAKNESS" in response_body(member, private_url, job)
        for viewer in (lead, other, mentor):
            assert viewer.get(personal).status_code == 404
            # Mentors cannot use any conversation thread. Project participants see no such thread.
            expected = 403 if viewer is mentor else 404
            assert viewer.get(private_url).status_code == expected
            assert viewer.get(state_url(private_url, job)).status_code == expected
            package = require(viewer.get(path + "/defense/package", params={"scope": "team"}))
            assert "PERSONAL_WEAKNESS" not in str(package)
        assert mentor.get(shared).status_code == 404
        assert require(other.get(shared)) == team
        question = require(send(member, team_url, "team", "The team will show the result."), 201)
        assert answer(member, team_url, question, private, "invalid").status_code == 404
        job = require(answer(member, team_url, question, team, "team"), 202)
        fake.return_value = review(ref=anchor(team))
        assert run(worker)
        prompt = fake.await_args.args[0]
        assert "PERSONAL_WEAKNESS" not in prompt.user and "PRIVATE_GAP" not in prompt.user
        assert "memory" not in context(prompt)
        assert "PRIVATE_GAP" not in str(get_history(lead, team_url))
        assert require(lead.get(shared))["clarification"]
        require(command(lead, grant_url + "/revoke", "withdraw", expected_version=2))
        assert mentor.get(path + "/defense/package", params={"scope": "team"}).status_code == 404
        assert mentor.get(personal).status_code == 404
        assert other.post(path + "/leave").status_code == 204
        assert require(lead.get(shared))["status"] == "stale"
        joined(lead, other, path)
        assert other.get(shared).status_code == 404
        assert require(member.get(shared))["prompts"] == []


def test_only_one_shared_turn_wins_and_no_feedback_after_source_change(settings):
    app, jobs, fake, _ = setup_dialogue(settings)
    with ExitStack() as stack:
        path, task, _, (lead, member, _, _) = clients(stack, app)
        state = begin(lead, path, "team")
        url = messages(path, spaces(lead, path)["team"])
        barrier = Barrier(2)

        def contender(pair):
            person, key = pair
            source = require(send(person, url, key, "My answer"), 201)
            barrier.wait(timeout=10)
            return person, answer(person, url, source, state, key)

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(contender, [(lead, "lead"), (member, "member")]))
        assert sorted(res.status_code for _, res in outcomes) == [202, 409]
        actor, job = next(
            (client, res.json()) for client, res in outcomes if res.status_code == 202
        )
        claimed = jobs.claim(dialogue=True)
        assert claimed[0] == job["id"]
        prepared = jobs.context(*claimed)
        require(decision(lead, route(path, task), "defer", 1))
        assert not jobs.complete(*claimed, prepared=prepared, result={"body": "STALE_TRAINING"})
        assert require(actor.get(state_url(url, job)))["state"] == "stale"
        assert not fake.await_count
        assert "STALE_TRAINING" not in str(get_history(member, url))
        assert (
            require(lead.get(path + "/defense/practice/" + state["session_id"]))["phase"] == "stale"
        )


def test_invalid_training_feedback_cannot_advance_turn_or_create_memory(settings):
    app, jobs, fake, worker = setup_dialogue(settings)
    with browser(app) as lead:
        register(lead, "lead")
        path, _, _ = materialize(lead)
        url = messages(path, spaces(lead, path)["private"])
        basis = require(lead.get(path + "/defense"))["basis"]
        for invalid in (False, 1, "true"):
            assert (
                command(
                    lead,
                    path + "/defense/practice",
                    "non-boolean",
                    scope="private",
                    expected_basis=basis,
                    explicit_consent=invalid,
                ).status_code
                == 422
            )
        state = begin(lead, path, "private")
        session = path + "/defense/practice/" + state["session_id"]
        source = require(send(lead, url, "first", "I can demonstrate my part."), 201)
        first = require(answer(lead, url, source, state, "first"), 202)
        fake.side_effect = [
            review(extra={"follow_up": None}),
            review(extra={"follow_up": "Why? How?"}),
        ]
        assert run(worker)
        assert require(lead.get(state_url(url, first)))["state"] == "failed"
        assert require(lead.get(session)) == state
        assert require(lead.get(path + "/memory")) == []
        second = require(send(lead, url, "second", "I can give the exact demonstration."), 201)
        job = require(answer(lead, url, second, state, "second"), 202)
        fake.side_effect = [review(ref=anchor(state), extra={"finding": "contradiction"})]
        assert run(worker)
        assert "Противоречие" in response_body(lead, url, job)
        assert require(lead.get(session))["clarification"]
