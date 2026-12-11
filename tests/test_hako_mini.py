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
        path, approved, (task, _) = materialize(lead)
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
        reply = require(send(lead, url, "reply", "Need an example", reply_to=question_id), 201)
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
