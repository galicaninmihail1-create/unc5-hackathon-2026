"""R-02. Scope, evidence and revocation for mentor requests and reviews."""

import sqlite3

import pytest
from test_auth import browser, register
from test_governance import command
from test_lobby import joined
from test_memberships import create
from test_planning import create_app
from test_retention import snapshot
from test_verification import require

from backend.database import store


def test_v44_upgrade_keeps_question_rows_and_rolls_back_both_tables(settings, monkeypatch):
    with monkeypatch.context() as legacy:
        legacy.setattr(store, "SCHEMA_VERSION", 43)
        app = create_app(settings)
        with browser(app) as lead, browser(app) as member:
            register(lead, "lead")
            register(member, "member")
            path = create(lead)
            joined(lead, member, path)
            url = path + "/mentor/questions"
            before = require(
                command(member, url, "original", text="Who can check the format?"), 201
            )
            cookies = member.cookies
        db = app.state.auth.database
        data = snapshot(db)
        assert len(data) == 122 and data["mentor_questions"][1]
    with monkeypatch.context() as fault:
        fault.setattr(store, "MENTOR_SCOPE_SCHEMA", (*store.MENTOR_SCOPE_SCHEMA, "INVALID DDL"))
        with pytest.raises(sqlite3.OperationalError):
            db.initialize()
    assert data == snapshot(db)
    with db.transaction() as repo:
        assert repo.connection.execute("PRAGMA user_version").fetchone() == (43,)
    for _ in range(2):
        db.initialize()
        current = snapshot(db)
        assert {k: current[k] for k in data} == data
        delta = current.keys() - data.keys()
        assert delta == {"mentor_question_aliases", "mentor_overviews"}
        assert not any(current[name][1] for name in delta)
        with db.transaction() as repo:
            conn = repo.connection
            assert conn.execute("PRAGMA user_version").fetchone() == (45,)
            assert conn.execute("PRAGMA quick_check").fetchall() == [("ok",)]
            assert not conn.execute("PRAGMA foreign_key_check").fetchall()
    with browser(create_app(settings)) as restored:
        restored.cookies.update(cookies)
        assert require(restored.get(url), 200) == [before]
        assert require(command(restored, url, "original", text=before["text"]), 201) == before


def test_document_precedes_delivery_keeps_citations_and_rechecks_after_edit(settings):
    from test_cases import manual
    from test_hako_proactive import notices

    entries = [
        ("Какой формат сдачи?", "Формат сдачи: репозиторий и видео"),
        ("Сколько минут длится защита?", "Продолжительность защиты: 7 минут"),
        ("Есть ли проектор?", "Проектор: есть"),
        ("Есть ли экран?", "Экран: нет"),
        ("Какие инструменты разрешены?", "Допустимые инструменты: локальные"),
        ("Каков регламент?", "Регламент: открытый показ"),
        ("Какие условия кейса?", "Условия кейса: подготовить образец"),
    ]
    app = create_app(settings)
    with browser(app) as lead, browser(app) as actor:
        register(lead, "lead")
        register(actor, "asker")
        path = create(lead)
        project = path.split("/")[-1]
        joined(lead, actor, path)
        url = path + "/mentor/questions"
        case = manual(lead, path, "\n".join(line for _, line in entries))
        for index, (text, citation) in enumerate(entries):
            result = require(command(actor, url, f"check-{index}", text=text), 201)
            assert result["status"] == "answered" and result["answer"] == citation
            meta = result["details"]
            assert meta["answer_source"] == "case" and meta["source_id"] == case["id"]
            assert meta["channel"] == "document" and meta["source_current"]
            assert meta["created_at"] == meta["answered_at"]
            assert result["allowed_actions"] == []
        assert require(lead.get(url), 200) == []
        assert not notices(lead, project, {"mentor_question"})
        manual(lead, path, "Проектор: есть\nПроектор: нет\nЭкран: уточняется", version=1)
        old = require(actor.get(url + "/" + result["question_id"]), 200)
        assert not old["details"]["source_current"]
        for index in (2, 3):
            new = require(command(actor, url, f"ambiguous-{index}", text=entries[index][0]), 201)
            assert new["details"]["channel"] == "responsible" and new["answer"] is None
            assert new["status"] == "routed"
        assert len(notices(lead, project, {"mentor_question"})) == 2


def test_question_reuses_only_same_audience_and_notifies_current_recipients(settings):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import ExitStack

    from test_hako_proactive import notices
    from test_shared_feedback import grant_team
    from test_work_support import team

    with ExitStack() as stack:
        app, path, (root, child), (lead, member, mentor) = team(stack, settings, with_mentor=True)
        other = stack.enter_context(browser(app))
        register(other, "other")
        joined(lead, other, path)
        grant = grant_team(lead, mentor, path)
        url = path + "/mentor/questions"
        project = path.split("/")[-1]
        source = {
            "task_id": root["id"],
            "text": "Allowed tools?",
            "topic": "tools",
            "needed": "RESTRICTED_ASK",
            "attempts": "Read project terms",
            "priority": "high",
        }
        with ThreadPoolExecutor(2) as pool:

            def ask(key):
                return require(command(member, url, key, **source), 201)

            a, b = pool.map(ask, ["first", "second"])
        assert a == b
        assert command(member, url, "second", **(source | {"text": "Different"})).status_code == 409
        addr = url + "/" + a["question_id"]
        assert a["status"] == "routed" and a["details"]["channel"] == "mentor"
        assert a["details"]["needed"] == "RESTRICTED_ASK"
        for recipient in [mentor, lead]:
            messages = notices(recipient, project, {"mentor_question"})
            assert len(messages) == 1
            assert "RESTRICTED_ASK" not in str(messages) and a["question_id"] not in str(messages)
            assert require(recipient.get(addr), 200)["allowed_actions"] == ["reply"]
        assert not notices(other, project, {"mentor_question"})
        assert other.get(addr).status_code == 404
        assert (
            command(member, addr + "/reply", "wrong", text="Self", expected_version=1).status_code
            == 403
        )
        answer = {
            "text": "ASK_RESPONSE",
            "source_label": "Published clarification 12",
            "expected_version": 1,
        }
        before = require(member.get(path + "/plan"), 200)
        result = require(command(mentor, addr + "/reply", "human", **answer), 200)
        assert result["details"]["answer_source"] == "human" and result["details"]["answered_at"]
        assert result["details"]["source_label"] == answer["source_label"]
        assert command(lead, addr + "/reply", "other", **answer).status_code == 409
        assert (
            command(
                mentor, addr + "/reply", "human", **(answer | {"source_label": "Different"})
            ).status_code
            == 409
        )
        assert ask("first") == ask("second") == ask("third") == result
        assert require(member.get(path + "/plan"), 200) == before
        for recipient in [lead, member]:
            messages = notices(recipient, project, {"mentor_answer", "mentor_question"})
            assert [i["kind"] for i in messages] == ["mentor_answer"]
            assert "ASK_RESPONSE" not in str(messages)
        assert not notices(other, project, {"mentor_answer"})
        other_question = require(command(other, url, "third", **source), 201)
        assert other_question["question_id"] != a["question_id"] and not other_question["answer"]
        require(command(lead, grant + "/revoke", "withdraw", expected_version=2), 200)
        assert not notices(mentor, project, {"mentor_question", "mentor_answer"})
        assert mentor.get(addr).status_code == 404
        assert not require(member.get(addr), 200)["details"]["source_current"]
        assert ask("again")["details"]["channel"] == "responsible"
        assert ask("again")["question_id"] != result["question_id"]


def test_unavailable_channel_and_minimal_notification_do_not_grant_private_question(settings):
    from contextlib import ExitStack

    from test_hako_proactive import notices
    from test_shared_feedback import grant_team
    from test_work_support import team

    with ExitStack() as stack:
        _, path, (_, child), (lead, member, mentor) = team(stack, settings, with_mentor=True)
        url = path + "/mentor/questions"
        project = path.split("/")[-1]
        ask = {"text": "CLARIFY_FORMAT", "requirement_id": child["requirement_ids"][0]}
        unsent = require(command(lead, url, "alone", **ask), 201)
        assert unsent["status"] == "no_channel" and unsent["answer"] is None
        assert not require(mentor.get(url), 200)
        grant_team(lead, mentor, path)
        assert not require(mentor.get(url), 200)
        current = require(command(lead, url, "try-again", **ask), 201)
        assert current["question_id"] != unsent["question_id"]
        address = url + "/" + current["question_id"]
        assert member.get(address).status_code == 404
        require(
            command(
                mentor, address + "/reply", "response", text="PRIVATE_REPLY", expected_version=1
            ),
            200,
        )
        notices_now = notices(member, project, {"mentor_answer"})
        assert len(notices_now) == 1
        assert all(
            text not in str(notices_now)
            for text in ("CLARIFY_FORMAT", "PRIVATE_REPLY", current["question_id"])
        )
        assert member.get(address).status_code == 404


def test_approved_requirement_citation_and_competing_replies(settings):
    from concurrent.futures import ThreadPoolExecutor

    from test_cases import draft, item, manual, publish, source
    from test_shared_feedback import grant_team

    with (
        browser(app := create_app(settings)) as lead,
        browser(app) as member,
        browser(app) as mentor,
    ):
        for i, c in enumerate((lead, member, mentor)):
            register(c, f"reader{i}")
        path = create(lead)
        joined(lead, member, path)
        joined(lead, mentor, path, "mentor")
        grant_team(lead, mentor, path)
        quote = "Формат сдачи: единый архив"
        case = manual(lead, path, "Deliver a README.\n" + quote)
        row = item(case, source=source(case, quote), description=quote)
        require(draft(lead, path, case, [row]), 200)
        approved = require(publish(lead, path, case), 200)
        requirement = approved["items"][0]["id"]
        url = path + "/mentor/questions"
        ask = {"text": "Какой формат сдачи?", "requirement_id": requirement}
        from_document = require(command(member, url, "doc", **ask), 201)
        assert from_document["answer"] == quote
        assert from_document["details"]["answer_source"] == "requirement"
        assert from_document["source_refs"] == [
            {"requirement_id": requirement, "revision_id": approved["id"]}
        ]
        assert mentor.get(url + "/" + from_document["question_id"]).status_code == 404
        follow_up = require(
            command(member, url, "human", **ask, needed="Confirm archive packaging"), 201
        )
        assert follow_up["status"] == "routed"
        address = url + "/" + follow_up["question_id"]
        with ThreadPoolExecutor(2) as pool:
            replies = list(
                pool.map(
                    lambda c: command(
                        c, address + "/reply", "respond", text="Written reply", expected_version=1
                    ),
                    [lead, mentor],
                )
            )
        assert sorted(r.status_code for r in replies) == [200, 409]
        assert require(member.get(address), 200)["version"] == 2
