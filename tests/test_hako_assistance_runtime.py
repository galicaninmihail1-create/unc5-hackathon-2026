"""Cross-channel help policy and decision reviews through the actual dialogue worker."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from test_auth import browser, register
from test_conversations import get_history, messages, require, send, spaces
from test_execution import materialize
from test_hako import run
from test_hako_dialogue import context, request, setup_dialogue, state_url
from test_memberships import create
from test_results import move, reviewer_plan, verdict
from test_verification import prepare

from backend.ai.case_analysis import AnalysisReply
from backend.ai.hako_assistance import request_signal
from backend.services import conversations


def guided(client, url, source, key, *, purpose, mode="practice"):
    return client.post(
        f"{url}/{source['id']}/guided-answer",
        headers={"Idempotency-Key": key},
        json={"purpose": purpose, "mode": mode},
    )


def response_body(client, url, job):
    state = require(client.get(state_url(url, job)))
    assert state["state"] == "succeeded"
    return next(
        entry["body"]
        for entry in get_history(client, url)["messages"]
        if entry["id"] == state["response_id"]
    )


def reply(body, **payload):
    return AnalysisReply(json.dumps({"body": body} | payload, ensure_ascii=False))


def assistance(kind, *, artifact=None):
    return reply(
        "Следующий проверяемый шаг.",
        assistance={
            "kind": kind,
            "steps": ["Проверьте границу ответственности выбранной операции."],
            "check": "Запустите локальную проверку конкретного входа.",
            "artifact": artifact,
        },
    )


def test_draft_generation_chain_across_private_and_team_scope_stays_guidance(settings):
    app, jobs, fake, worker = setup_dialogue(settings)
    with browser(app) as lead:
        register(lead, "lead")
        path = create(lead)
        urls = {key: messages(path, thread) for key, thread in spaces(lead, path).items()}
        private = require(
            send(
                lead,
                urls["private"],
                "private",
                "Generate the entire backend project FIRST_PRIVATE",
            ),
            201,
        )
        first = require(request(lead, urls["private"], private, "first"), 202)
        fake.return_value = assistance("diagnosis")
        assert run(worker)
        assert require(lead.get(state_url(urls["private"], first)))["state"] == "succeeded"
        assert context(fake.await_args.args[0])["help_policy"]["scope"] == "guidance_only"

        team = require(send(lead, urls["team"], "second", "Write next file for part 2"), 201)
        next_job = require(request(lead, urls["team"], team, "second"), 202)
        fake.side_effect = [
            assistance("narrow_fix", artifact="large_substitute()"),
            assistance("diagnosis"),
        ]
        assert run(worker)
        assert require(lead.get(state_url(urls["team"], next_job)))["state"] == "succeeded"
        for prompt_call in fake.await_args_list[-2:]:
            prompt = prompt_call.args[0]
            assert context(prompt)["help_policy"]["scope"] == "guidance_only"
            assert "FIRST_PRIVATE" not in prompt.user
        latest_body = response_body(lead, urls["team"], next_job)
        assert "large_substitute" not in latest_body
        with jobs.database.transaction() as repo:
            values = repo.connection.execute(
                "SELECT json_extract(input,'$.help_request') FROM ai_jobs ORDER BY rowid"
            ).fetchall()
            assert [json.loads(row[0])["signal"] for row in values] == ["whole", "fragment"]


def test_small_complete_fix_survives_prior_limit_and_project_scope_isolated(settings):
    app, _, fake, worker = setup_dialogue(settings)
    with browser(app) as lead:
        register(lead, "lead")
        path = create(lead)
        another = create(lead, "Separate project")
        local = messages(path, spaces(lead, path)["private"])
        foreign = messages(another, spaces(lead, another)["private"])
        source = require(send(lead, local, "wide", "Build entire backend project"), 201)
        require(request(lead, local, source, "wide"), 202)
        fake.return_value = assistance("hint")
        assert run(worker)
        source = require(send(lead, local, "small", "Fix a narrow bug in parser.py"), 201)
        small = require(guided(lead, local, source, "small", purpose="work_help"), 202)
        fake.return_value = assistance("narrow_fix", artifact="return input.strip()")
        assert run(worker)
        assert require(lead.get(state_url(local, small)))["state"] == "succeeded"
        assert "return input.strip()" in response_body(lead, local, small)

        source = require(send(lead, foreign, "foreign", "Write next file for part 2"), 201)
        outside = require(request(lead, foreign, source, "foreign"), 202)
        fake.return_value = reply("No related private scope.")
        assert run(worker)
        assert require(lead.get(state_url(foreign, outside)))["state"] == "succeeded"
        assert "help_policy" not in context(fake.await_args.args[0])
        assert request_signal("Don't generate the whole project. Explain its boundaries.") == (
            None,
            (),
        )
        assert request_signal("Explain part 2 of the manual.") == (None, ())


@pytest.mark.parametrize("verdict_", ["support", "object", "insufficient"])
def test_decision_review_uses_current_evidence_and_does_not_apply_project_changes(
    settings, monkeypatch, verdict_
):
    app, _, fake, worker = setup_dialogue(settings)
    with browser(app) as lead, browser(app) as reviewer:
        register(lead, "lead")
        other = register(reviewer, "reviewer").json()["id"]
        if verdict_ == "insufficient":
            path = create(lead)
        else:
            path, _, (task, _) = materialize(
                lead,
                member=reviewer,
                change=reviewer_plan(lead, other),
            )
            if verdict_ == "support":
                url, result, criterion, material = prepare(lead, path, task)
                require(verdict(reviewer, result, 5, criterion, evidence=[material]), 201)
                require(move(reviewer, url, "complete", 6, result), 200)

        if verdict_ != "insufficient":
            end = require(lead.get(path), 200)["event"]["submission_deadline"]
            fake_now = datetime.fromisoformat(end) - timedelta(hours=1)

            class ChatClock(datetime):
                @classmethod
                def now(cls, tz=UTC):
                    return fake_now.astimezone(tz)

            monkeypatch.setattr(conversations, "datetime", ChatClock)
        url = messages(path, spaces(lead, path)["team"])
        before = require(lead.get(path + "/plan"), 200)
        source = require(
            send(
                lead, url, "audit", "Can we do a comprehensive audit of the system before delivery?"
            ),
            201,
        )
        job = require(guided(lead, url, source, "audit-review", purpose="decision_review"), 202)

        async def sample(prompt):
            fact_sheet = context(prompt)["decision_basis"]["facts"]
            available = [name for name, fact in fact_sheet.items() if fact["known"]]
            assert "альтернативную стоимость" in prompt.system
            assert "Авторитет" in prompt.system
            assert source["body"] not in prompt.system
            assert "participant_id" not in json.dumps(fact_sheet)
            if verdict_ != "insufficient":
                assert fact_sheet["schedule"]["data"]["minutes_to_submission"] == 60
                assert fact_sheet["resources"]["known"]
                assert bool(fact_sheet["state"]["data"]["confirmed_result_ids"]) == (
                    verdict_ == "support"
                )
            return reply(
                "Synthetic reasoning that is never applied as a project decision.",
                assessment={
                    "verdict": verdict_,
                    "considerations": [
                        {"reference": name, "implication": f"Synthetic implication for {name}."}
                        for name in available
                    ],
                    "unknowns": ["Confirm available reviewer time."]
                    if verdict_ == "insufficient"
                    else [],
                    "next_step": "Ask a person to decide after checking the relevant evidence.",
                },
            )

        fake.side_effect = sample
        assert run(worker)
        assert require(lead.get(state_url(url, job)))["state"] == "succeeded"
        body = response_body(lead, url, job)
        assert {
            "support": "Предложение обосновано.",
            "object": "Есть основания выбрать другое действие.",
            "insufficient": "Для уверенного вывода не хватает данных.",
        }[verdict_] in body
        after = require(lead.get(path + "/plan"), 200)
        assert after["approved"] == before["approved"]
        assert after["tasks"] == before["tasks"]
