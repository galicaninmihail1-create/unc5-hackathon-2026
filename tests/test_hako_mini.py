from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from test_auth import browser, register
from test_conversations import get_history, messages, require, send, spaces
from test_execution import materialize
from test_lobby import joined
from test_planning import create_app
from test_sync import feed, snapshot

from backend.services import hako_mini
from backend.services.errors import DomainError

NOW = datetime(2026, 12, 11, 6, tzinfo=UTC)


def test_private_initiative_reuses_history_and_requires_explicit_answer(settings):
    app = create_app(settings)
    db = app.state.auth.database
    with browser(app) as lead, browser(app) as member:
        owner = register(lead, "lead").json()["id"]
        outsider = register(member, "member").json()["id"]
        path, approved, (task, other) = materialize(lead)
        joined(lead, member, path)
        project = path.rsplit("/", 1)[-1]
        task_id = UUID(task["id"])
        thread = spaces(lead, path)["private"]
        url = messages(path, thread)
        outsider_cursor = snapshot(member, path)["cursor"]

        with db.transaction(write=True) as repo:
            conn = repo.connection
            question = hako_mini.open_for_task(
                conn, project, owner, task_id, approved["version"], now=NOW
            )
            assert (
                hako_mini.open_for_task(
                    conn,
                    project,
                    owner,
                    task_id,
                    approved["version"],
                    now=NOW,
                )
                == question
            )
            with pytest.raises(DomainError, match="найти"):
                hako_mini.get(conn, project, outsider, question["question_id"])

        rows = get_history(lead, url, task_id=task["id"])["messages"]
        assert [row["id"] for row in rows] == [question["question_id"]]
        assert rows[0]["author_kind"] == "hako"
        assert feed(member, path, outsider_cursor)["events"] == []

        question_id = question["question_id"]
        with db.transaction(write=True) as repo:
            conn = repo.connection
            read = hako_mini.act(
                conn,
                project,
                owner,
                question_id,
                "read",
                action="read",
                expected_version=1,
                now=NOW,
            )
            assert read["state"] == "pending" and read["version"] == 1
            kwargs = {
                "action": "snooze",
                "expected_version": 1,
                "now": NOW,
                "until": NOW + timedelta(hours=1),
            }
            snoozed = hako_mini.act(conn, project, owner, question_id, "snooze", **kwargs)
            assert snoozed["state"] == "snoozed"
            assert hako_mini.act(conn, project, owner, question_id, "snooze", **kwargs) == snoozed

        unrelated = require(send(lead, url, "unrelated", "Another conversation"), 201)
        with db.transaction() as repo:
            assert hako_mini.get(repo.connection, project, owner, question_id)["state"] == "snoozed"
        assert (
            send(
                lead, url, "wrong", "Other task", reply_to=question_id, task_id=other["id"]
            ).status_code
            == 422
        )
        reply = require(send(lead, url, "reply", "Need an example", reply_to=question_id), 201)
        assert reply["task_id"] == task["id"]
        assert [r["id"] for r in get_history(lead, url, task_id=task["id"])["messages"]] == [
            reply["id"],
            question_id,
        ]
        same = require(
            lead.post(
                path + f"/mini-dialogues/{question_id}/actions",
                json={"action": "answer", "body": "Need an example", "expected_state_version": 2},
                headers={"Idempotency-Key": "reply"},
            ),
            200,
        )
        assert same["answer_id"] == reply["id"]
        assert (
            require(send(lead, url, "reply", "Need an example", reply_to=question_id), 201) == reply
        )
        assert (
            send(lead, url, "second", "Different answer", reply_to=question_id).status_code == 409
        )
        with db.transaction() as repo:
            final = hako_mini.get(repo.connection, project, owner, question_id)
            assert final["state"] == "answered" and final["answer_id"] == reply["id"]
        assert [row["id"] for row in get_history(lead, url)["messages"]] == [
            reply["id"],
            unrelated["id"],
            question_id,
        ]


def test_mini_creation_and_answer_roll_back_with_personal_event(settings, monkeypatch):
    app = create_app(settings)
    db = app.state.auth.database
    with browser(app) as lead:
        owner = register(lead, "lead").json()["id"]
        path, approved, (task, _) = materialize(lead)
        project = path.rsplit("/", 1)[-1]
        task_id = UUID(task["id"])
        url = messages(path, spaces(lead, path)["private"])
        publish = hako_mini.sync_publish.publish

        def fail_after_event(*args, **kwargs):
            publish(*args, **kwargs)
            raise RuntimeError("Injected private publication failure")

        def open_question():
            with db.transaction(write=True) as repo:
                return hako_mini.open_for_task(
                    repo.connection, project, owner, task_id, approved["version"], now=NOW
                )

        cursor = snapshot(lead, path)["cursor"]
        with monkeypatch.context() as patch:
            patch.setattr(hako_mini.sync_publish, "publish", fail_after_event)
            with pytest.raises(RuntimeError, match="publication failure"):
                open_question()
        assert get_history(lead, url)["messages"] == []
        assert feed(lead, path, cursor)["events"] == []

        question_id = open_question()["question_id"]
        cursor = snapshot(lead, path)["cursor"]
        with monkeypatch.context() as patch:
            patch.setattr(hako_mini.sync_publish, "publish", fail_after_event)
            with pytest.raises(RuntimeError, match="publication failure"):
                send(lead, url, "answer", "Checked the log", reply_to=question_id)
        with db.transaction() as repo:
            assert hako_mini.get(repo.connection, project, owner, question_id)["state"] == "pending"
        assert [row["id"] for row in get_history(lead, url)["messages"]] == [question_id]
        assert feed(lead, path, cursor)["events"] == []
        assert require(send(lead, url, "answer", "Checked the log", reply_to=question_id), 201)


def test_server_choices_are_private_answers_only_and_follow_the_current_version(settings):
    from test_hako_discussions_http import write

    app = create_app(settings)
    with browser(app) as lead, browser(app) as other:
        register(lead, "owner")
        register(other, "peer")
        path, approved, (task, extra) = materialize(lead, member=other)

        def jobs():
            with app.state.auth.database.transaction() as repo:
                return repo.connection.execute(
                    "SELECT id,operation,state,attempts FROM ai_jobs ORDER BY id"
                ).fetchall()

        baseline = jobs()
        assert all(job[1] != "conversation" for job in baseline)
        root = path + "/mini-dialogues"
        prompt = require(
            write(
                lead, root, "open", task_id=task["id"], expected_source_version=approved["version"]
            ),
            201,
        )
        route = f"{root}/{prompt['question_id']}/actions"
        selected = next(opt for opt in prompt["options"] if opt["option_id"] == "help")
        payload = dict(action="answer", expected_state_version=1, option_id="help")
        assert write(other, route, "outsider", **payload).status_code == 404
        for changes in (
            {"body": "Override"},
            {"option_id": "each"},
            {"task_id": extra["id"]},
            {"author_kind": "hako"},
            {"action": "cancel"},
        ):
            assert write(lead, route, "invalid", **(payload | changes)).status_code == 422
        delayed = require(
            write(
                lead,
                route,
                "later",
                action="snooze",
                expected_state_version=1,
                until=(datetime.now(UTC) + timedelta(hours=1)).isoformat(),
            ),
            200,
        )
        assert "resume" in delayed["allowed_actions"] and delayed["answer_id"] is None
        assert write(lead, route, "old", **payload).status_code == 409
        resumed = require(
            write(lead, route, "resume", action="resume", expected_state_version=2), 200
        )
        assert resumed["state"] == "pending" and resumed["version"] == 3
        payload["expected_state_version"] = resumed["version"]
        answer = require(write(lead, route, "answer", **payload), 200)
        assert require(write(lead, route, "answer", **payload), 200) == answer
        assert answer["state"] == "answered" and not answer["options"]
        assert "answer" not in answer["allowed_actions"]
        assert write(lead, route, "other", **payload).status_code == 409
        history = get_history(lead, messages(path, spaces(lead, path)["private"]))["messages"]
        assert (
            history[0]["body"] == selected["text"]
            and history[0]["reply_to"] == prompt["question_id"]
        )
        assert history[0]["id"] == answer["answer_id"]
        assert not require(other.get(root), 200)
        assert jobs() == baseline


def test_one_answer_wins_across_chat_and_widget_and_stops_the_reminder(settings):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import ExitStack
    from time import time

    from test_hako_discussions_http import write
    from test_hako_proactive import notices
    from test_work_support import problem, route, team

    from backend.services import hako_proactive

    with ExitStack() as stack:
        app, path, (task, _), (lead, _, _) = team(stack, settings)
        project = path.rsplit("/", 1)[-1]
        problem(lead, route(path, task))
        (question,) = require(lead.get(path + "/mini-dialogues"), 200)
        qid = question["question_id"]
        url = messages(path, spaces(lead, path)["private"])
        hako_proactive.scan(
            app.state.auth.database,
            settings,
            now=int(time()) + hako_proactive.FOLLOW_UP_SECONDS + 1,
        )
        reminder = {"critical_blocker_reminder"}
        assert notices(lead, project, reminder)
        with ThreadPoolExecutor(max_workers=2) as pool:
            chat = pool.submit(send, lead, url, "text", "Another response", reply_to=qid)
            widget = pool.submit(
                write,
                lead,
                path + f"/mini-dialogues/{qid}/actions",
                "fixed",
                action="answer",
                option_id="help",
                expected_state_version=1,
            )
            assert (chat.result().status_code, widget.result().status_code) in {
                (201, 409),
                (409, 200),
            }
        (current,) = require(lead.get(path + "/mini-dialogues"), 200)
        history = get_history(lead, url, task_id=task["id"])["messages"]
        assert [m["id"] for m in history] == [current["answer_id"], qid]
        assert not notices(lead, project, reminder)
