"""Cross-channel help policy and decision reviews through the actual dialogue worker."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from conftest import drop_group_dialogue, drop_problem_merges, drop_scoped_usage
from test_auth import browser, register
from test_conversations import get_history, messages, require, send, spaces
from test_execution import materialize
from test_governance import command
from test_hako import run
from test_hako_dialogue import context, request, setup_dialogue, state_url
from test_lobby import joined
from test_memberships import create
from test_results import move, reviewer_plan, verdict
from test_verification import prepare

from backend.ai.case_analysis import AnalysisReply
from backend.ai.hako_assistance import request_signal
from backend.services import conversations


def guided(client, url, source, key, *, purpose, mode="practice", **extra):
    return client.post(
        f"{url}/{source['id']}/guided-answer",
        headers={"Idempotency-Key": key},
        json={"purpose": purpose, "mode": mode} | extra,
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


def test_protected_defense_feedback_and_audience(settings):
    app, jobs, fake, worker = setup_dialogue(settings, hako_daily_requests=3)
    with browser(app) as lead, browser(app) as teammate:
        register(lead, "lead")
        register(teammate, "teammate")
        path, _, _ = materialize(lead, member=teammate)
        base = path + "/defense"
        defense = require(lead.get(base))
        assert defense["defense_at"]
        horizon = datetime.fromisoformat(defense["defense_at"]) - timedelta(hours=3)
        jobs.clock = horizon.timestamp
        private = messages(path, spaces(lead, path)["private"])
        team = messages(path, spaces(lead, path)["team"])
        mate_private = messages(path, spaces(teammate, path)["private"])
        shared = {"expected_basis": defense["basis"], "explicit_consent": True}
        practice = require(
            command(lead, base + "/practice", "private", scope="private", **shared), 201
        )
        group = require(command(lead, base + "/practice", "team", scope="team", **shared), 201)

        ordinary = require(send(lead, private, "plain", "Explain the next step."), 201)
        plain_job = require(request(lead, private, ordinary, "plain"), 202)
        fake.return_value = reply("Manually verify the next step.")
        assert run(worker)
        assert response_body(lead, private, plain_job) == "Manually verify the next step."
        ordinary = require(send(lead, private, "repeat", "Explain the check."), 201)
        blocked = require(request(lead, private, ordinary, "repeat"), 202)
        assert run(worker)
        failure = require(lead.get(state_url(private, blocked)))
        assert (failure["state"], failure["error_code"]) == ("failed", "ai_unavailable")
        assert fake.await_count == 1

        team_answer = require(send(lead, team, "team", "The demo shows the goal."), 201)
        wrong = require(send(teammate, mate_private, "wrong", "May I read it?"), 201)
        for client, url, source in ((lead, team, team_answer), (teammate, mate_private, wrong)):
            assert (
                guided(
                    client,
                    url,
                    source,
                    "wrong",
                    purpose="defense_review",
                    question_index=0,
                    practice_id=practice["session_id"],
                ).status_code
                == 404
            )

        private_answer = require(send(lead, private, "answer", "PRIVATE_TRAINING_ANSWER"), 201)
        private_job = require(
            guided(
                lead,
                private,
                private_answer,
                "feedback",
                purpose="defense_review",
                question_index=0,
                practice_id=practice["session_id"],
            ),
            202,
        )
        fake.return_value = assistance("explanation")
        assert run(worker)
        assert "Проверка" in response_body(lead, private, private_job)
        assert context(fake.await_args.args[0])["defense_question"]["question"] == {
            key: value for key, value in practice["prompts"][0].items() if value is not None
        }
        team_job = require(
            guided(
                lead,
                team,
                team_answer,
                "team-review",
                purpose="defense_review",
                question_index=0,
                practice_id=group["session_id"],
            ),
            202,
        )
        assert run(worker)
        assert "Проверка" in response_body(lead, team, team_job)
        assert "PRIVATE_TRAINING_ANSWER" not in fake.await_args.args[0].user
        assert fake.await_count == 3
        after = require(lead.get(base))
        assert after["basis"] == defense["basis"] and after["submission"] is None
        assert "PRIVATE_TRAINING_ANSWER" not in json.dumps(get_history(teammate, team))


def test_queue_takes_turns_across_projects_and_participants(settings):
    app, jobs, fake, worker = setup_dialogue(settings)
    fake.return_value = reply("Local synthetic answer.")
    with browser(app) as lead, browser(app) as teammate:
        register(lead, "lead")
        register(teammate, "teammate")
        path = create(lead)
        second = create(lead, "Separate project with ready work")
        joined(lead, teammate, path)
        jobs.clock = lambda: 1700000000
        local = messages(path, spaces(lead, path)["private"])
        member = messages(path, spaces(teammate, path)["private"])
        foreign = messages(second, spaces(lead, second)["private"])
        jobs_in_order = []
        for i, (client, url) in enumerate(
            ((lead, local), (lead, local), (teammate, member), (lead, foreign))
        ):
            source = require(send(client, url, f"turn-{i}", f"Question number {i}"), 201)
            jobs_in_order.append(require(request(client, url, source, f"turn-{i}"), 202)["id"])
        for _ in jobs_in_order:
            assert run(worker)
        with jobs.database.transaction() as repo:
            order = repo.connection.execute("SELECT job_id FROM ai_usage ORDER BY rowid").fetchall()
        assert [row[0] for row in order] == [jobs_in_order[i] for i in (0, 3, 2, 1)]


def test_upgrade_v25_keeps_project_order_and_rolls_back_on_invalid_ddl(settings, monkeypatch):
    from sqlite3 import OperationalError

    from backend.database import store

    app, jobs, _, _ = setup_dialogue(settings)
    with browser(app) as lead:
        register(lead, "lead")
        path = create(lead)
    project = path.rsplit("/", 1)[-1]
    db = jobs.database
    with db.transaction(write=True) as repo:
        conn = repo.connection
        conn.execute("INSERT INTO hako_queue_turns VALUES (?, 7)", (project,))
        conn.execute("DROP TRIGGER protected_archive_no_new_lead")
        conn.execute("DROP TRIGGER protected_archive_no_lead_change")
        conn.execute("ALTER TABLE chat_mini_questions DROP COLUMN source_blocker_id")
        conn.execute("DROP TABLE project_outcomes")
        conn.execute("ALTER TABLE personal_data_exports DROP COLUMN sections")
        conn.execute("ALTER TABLE discussion_moderation DROP COLUMN context")
        conn.execute("ALTER TABLE discussion_ballots DROP COLUMN expressed_dissent")
        conn.execute("DROP TABLE guest_identities")
        conn.execute("DROP TABLE project_sealed_archives")
        conn.execute("DROP TABLE account_tombstones")
        drop_scoped_usage(conn)
        conn.execute("DROP TABLE hako_actor_turns")
        drop_problem_merges(conn)
        drop_group_dialogue(conn)
        conn.execute("PRAGMA user_version=25")

    schema = store.ACTOR_TURNS_SCHEMA
    monkeypatch.setattr(store, "ACTOR_TURNS_SCHEMA", "CREATE TABLE")
    with pytest.raises(OperationalError):
        db.initialize()
    with db.transaction() as repo:
        assert repo.connection.execute("PRAGMA user_version").fetchone() == (25,)
        assert repo.connection.execute("SELECT * FROM hako_queue_turns").fetchone() == (project, 7)

    monkeypatch.setattr(store, "ACTOR_TURNS_SCHEMA", schema)
    db.initialize()
    db.initialize()
    with db.transaction() as repo:
        assert repo.connection.execute("PRAGMA user_version").fetchone() == (36,)
        assert repo.connection.execute("PRAGMA quick_check").fetchone() == ("ok",)
        assert repo.connection.execute("PRAGMA foreign_key_check").fetchall() == []
        assert repo.connection.execute("SELECT * FROM hako_queue_turns").fetchone() == (project, 7)
        assert repo.connection.execute("SELECT * FROM hako_actor_turns").fetchall() == []


def test_external_prompt_uses_permitted_task_without_exposing_private_tool_declaration(settings):
    app, _, fake, worker = setup_dialogue(settings)
    with browser(app) as lead, browser(app) as participant:
        register(lead, "lead")
        register(participant, "worker")
        path, _, (task, _) = materialize(lead, member=participant)
        team = messages(path, spaces(lead, path)["team"])
        private = messages(path, spaces(lead, path)["private"])
        leaver_view = messages(path, spaces(participant, path)["team"])
        response = lead.put(
            path + "/skills/me/tools/cursor",
            json={"availability": "available", "access": "paid", "expected_version": 0},
        )
        require(response, 200)
        for channel in (private, team):
            source = require(
                send(lead, channel, "prompt", "Prepare an external developer prompt."), 201
            )
            intent = require(
                guided(
                    lead,
                    channel,
                    source,
                    "prompt",
                    purpose="external_prompt",
                    task_id=task["id"],
                    tool="cursor",
                ),
                202,
            )
            fake.return_value = assistance("external_prompt")
            assert run(worker)
            data = context(fake.await_args.args[0])["work_package"]
            assert data["sources"]["task_id"] == task["id"]
            assert data["target"] == "cursor" and data["task"]["title"] == task["title"]
            assert ("tool_declaration" in data) == (channel == private)
            assert "Следующий" in response_body(lead, channel, intent)
        unrelated = require(
            send(participant, leaver_view, "prompt", "Request a private task package."), 201
        )
        assert (
            guided(
                participant,
                leaver_view,
                unrelated,
                "other-task",
                purpose="external_prompt",
                task_id=task["id"],
                tool="cursor",
            ).status_code
            == 404
        )
        assert fake.await_count == 2


def test_direction_adaptation_uses_only_own_confirmed_work_in_private_help(settings):
    app, _, fake, worker = setup_dialogue(settings)
    with browser(app) as lead, browser(app) as teammate, browser(app) as outsider:
        register(lead, "lead")
        register(outsider, "outsider")
        reviewer = register(teammate, "reviewer").json()["id"]
        path, _, (first, next_task) = materialize(
            lead, member=teammate, change=reviewer_plan(lead, reviewer)
        )
        competence = path + "/skills/me/competence"
        selected = {"task_id": next_task["id"]}
        empty = require(lead.get(competence, params=selected))
        assert empty["confirmed_work"] == []
        assert empty["declared_interest"] is True
        assert empty["observation"] == {
            "basis": "hypothesis",
            "next_step": "ask_preferred_depth",
        }
        assert outsider.get(competence, params=selected).status_code == 404

        url, result, criterion, material = prepare(lead, path, first)
        require(verdict(teammate, result, 5, criterion, evidence=[material]), 201)
        require(move(teammate, url, "complete", 6, result), 200)
        current = require(lead.get(competence, params=selected))
        assert [ref["task_id"] for ref in current["confirmed_work"]] == [first["id"]]
        assert current["observation"]["next_step"] == "offer_checklist"
        assert require(teammate.get(competence, params=selected))["confirmed_work"] == []

        private, team = (messages(path, spaces(lead, path)[kind]) for kind in ("private", "team"))
        for channel in (private, team):
            source = require(send(lead, channel, "depth", "Help choose a checking strategy."), 201)
            require(guided(lead, channel, source, "depth", purpose="work_help", **selected), 202)
            fake.return_value = assistance("explanation")
            assert run(worker)
            projection = context(fake.await_args.args[0])
            if channel == private:
                assert projection["competence"]["confirmed_work"][0]["task_id"] == first["id"]
            else:
                assert "competence" not in projection and "declared_profile" not in projection


@pytest.mark.parametrize("kind", ["starter", "continuation"])
def test_guided_package_respects_the_requested_kind_and_private_scope(settings, kind):
    app, _, fake, worker = setup_dialogue(settings)
    with browser(app) as lead:
        register(lead, "lead")
        path, _, (task, _) = materialize(lead)
        selected = {"task_id": task["id"], "package_kind": kind}
        team = messages(path, spaces(lead, path)["team"])
        private = messages(path, spaces(lead, path)["private"])
        team_source = require(send(lead, team, "package", "Prepare a working prompt."), 201)
        assert (
            guided(
                lead, team, team_source, "package", purpose="external_prompt", **selected
            ).status_code
            == 404
        )
        own = require(send(lead, private, "package", "Prepare a working prompt."), 201)
        require(guided(lead, private, own, "package", purpose="external_prompt", **selected), 202)
        fake.return_value = assistance("external_prompt")
        assert run(worker)
        manifest = context(fake.await_args.args[0])["work_package"]
        assert manifest["purpose"] == kind and kind in manifest
        assert fake.await_count == 1


@pytest.mark.parametrize("scope", ["project", "actor"])
def test_scoped_budgets_are_private_and_isolated(settings, scope):
    from test_auth import PASSWORD, ROOT

    app, jobs, fake, worker = setup_dialogue(settings, **{f"hako_{scope}_daily_requests": 1})
    fake.return_value = reply("Synthetic answer.")
    with browser(app) as lead, browser(app) as member:
        register(lead, "lead")
        register(member, "member")
        project = create(lead)
        another = create(lead, "Another project")
        joined(lead, member, project)
        actor_private = messages(project, spaces(member, project)["private"])
        lead_private = messages(project, spaces(lead, project)["private"])
        foreign = messages(another, spaces(lead, another)["private"])

        def submit(client, url, key):
            source = require(send(client, url, key, "Explain the next step."), 201)
            queued = require(request(client, url, source, key), 202)
            assert run(worker)
            return require(client.get(state_url(url, queued)))

        if scope == "project":
            assert submit(member, actor_private, "first")["state"] == "succeeded"
            assert (
                member.request(
                    "DELETE",
                    ROOT + "/auth/account",
                    json={"password": PASSWORD, "confirm_deletion": True},
                ).status_code
                == 204
            )
            assert submit(lead, foreign, "unrelated")["state"] == "succeeded"
            denied = submit(lead, lead_private, "same-project")
        else:
            assert submit(lead, lead_private, "first")["state"] == "succeeded"
            assert submit(member, actor_private, "other-actor")["state"] == "succeeded"
            denied = submit(lead, foreign, "same-actor")
        assert (denied["state"], denied["error_code"]) == ("failed", "ai_unavailable")
        assert fake.await_count == 2
        with jobs.database.transaction() as repo:
            usage = repo.connection.execute(
                "SELECT job_id,charged_project_id,charged_actor_id FROM ai_usage ORDER BY rowid"
            ).fetchall()
        assert len(usage) == 2 and all(row[1] for row in usage)
        if scope == "project":
            assert usage[0][0] is None and usage[0][2] is None
            assert usage[1][0] and usage[1][2]
        else:
            assert all(row[0] and row[2] for row in usage)


def test_personal_defense_reserve_survives_exhaustion_of_project_reserve(settings):
    app, jobs, fake, worker = setup_dialogue(
        settings, hako_daily_requests=4, hako_project_daily_requests=4, hako_actor_daily_requests=2
    )
    with browser(app) as lead, browser(app) as teammate:
        register(lead, "lead")
        register(teammate, "teammate")
        path, _, _ = materialize(lead, member=teammate)
        base = path + "/defense"
        defense = require(lead.get(base))
        jobs.clock = (datetime.fromisoformat(defense["defense_at"]) - timedelta(hours=3)).timestamp
        urls = [messages(path, spaces(client, path)["private"]) for client in (lead, teammate)]

        def review(client, url, key):
            practice = require(
                command(
                    client,
                    base + "/practice",
                    key,
                    scope="private",
                    expected_basis=defense["basis"],
                    explicit_consent=True,
                ),
                201,
            )
            source = require(send(client, url, key, "The prototype shows the requirement."), 201)
            return require(
                guided(
                    client,
                    url,
                    source,
                    key,
                    purpose="defense_review",
                    practice_id=practice["session_id"],
                    question_index=0,
                ),
                202,
            )

        first = review(lead, urls[0], "first")
        fake.side_effect = [reply("Unstructured reply"), assistance("explanation")]
        assert run(worker)
        assert response_body(lead, urls[0], first)
        assert fake.await_count == 2

        fake.side_effect = None
        fake.return_value = reply("Synthetic ordinary response.")
        src = require(send(teammate, urls[1], "ordinary", "How do I check it?"), 201)
        normal = require(request(teammate, urls[1], src, "ordinary"), 202)
        assert run(worker)
        assert response_body(teammate, urls[1], normal)

        fake.return_value = assistance("explanation")
        personal = review(teammate, urls[1], "personal")
        assert run(worker)
        assert response_body(teammate, urls[1], personal)
        assert fake.await_count == 4


@pytest.mark.parametrize("env", ["HAKO_PROJECT_DAILY_REQUESTS", "HAKO_ACTOR_DAILY_REQUESTS"])
def test_scoped_budget_configuration_distinguishes_blank_zero_and_invalid(monkeypatch, env):
    from backend.config import Settings

    field = env.lower()
    for value, expected in (("", None), ("0", 0), ("7", 7)):
        monkeypatch.setenv(env, value)
        assert getattr(Settings.from_env(), field) == expected
    for value in ("bad", "-1", "100001"):
        monkeypatch.setenv(env, value)
        with pytest.raises(ValueError, match=env):
            Settings.from_env()


def test_v33_backfills_paid_calls_and_rolls_back_transactional_ddl(settings, monkeypatch):
    from sqlite3 import OperationalError

    from backend.database import store

    app, jobs, fake, worker = setup_dialogue(settings)
    fake.return_value = reply("This call must retain its scope.")
    with monkeypatch.context() as old:
        old.setattr(store, "SCHEMA_VERSION", 32)
        with browser(app) as lead:
            actor = register(lead, "lead").json()["id"]
            path = create(lead)
            url = messages(path, spaces(lead, path)["private"])
            source = require(send(lead, url, "legacy", "A legacy question."), 201)
            require(request(lead, url, source, "legacy"), 202)
            assert run(worker)
    db = jobs.database
    with db.transaction() as repo:
        original = repo.connection.execute("SELECT id,outcome,reserved_at FROM ai_usage").fetchall()
    assert len(original) == 1
    with monkeypatch.context() as broken:
        broken.setattr(store, "SCOPED_USAGE_SCHEMA", (*store.SCOPED_USAGE_SCHEMA, "INVALID DDL"))
        with pytest.raises(OperationalError):
            db.initialize()
    with db.transaction() as repo:
        conn = repo.connection
        assert conn.execute("PRAGMA user_version").fetchone() == (32,)
        assert conn.execute("SELECT id,outcome,reserved_at FROM ai_usage").fetchall() == original
        assert "charged_project_id" not in {
            row[1] for row in conn.execute("PRAGMA table_info(ai_usage)")
        }
    db.initialize()
    db.initialize()
    with db.transaction() as repo:
        conn = repo.connection
        assert conn.execute("SELECT id,outcome,reserved_at FROM ai_usage").fetchall() == original
        assert conn.execute(
            "SELECT charged_project_id,charged_actor_id,charged_defense FROM ai_usage"
        ).fetchone() == (path.rsplit("/", 1)[-1], actor, 0)
        assert conn.execute("PRAGMA quick_check").fetchone() == ("ok",)
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
