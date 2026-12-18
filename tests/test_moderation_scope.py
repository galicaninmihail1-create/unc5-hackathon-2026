"""Private moderation evidence, continuous authority and admission checks (R-03-T03)."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import UTC, datetime
from time import time

import pytest
from test_auth import browser, register
from test_governance import activate_collective, command, offer, votes
from test_hako_discussions_http import write
from test_hako_proactive import notices
from test_lobby import joined
from test_planning import create_app
from test_problem_conflict import ballot, close, create, invite, prepare, remove
from test_verification import require

from backend.database import store
from backend.services import hako_proactive


def case(client, path):
    item = require(client.get(path + "/discussion-disputes"), 200)[0]
    return path + "/discussion-disputes/" + item["dispute_id"]


def act(person, url, verb, version, **payload):
    return require(
        write(
            person,
            url + "/actions",
            verb + str(version),
            action=verb,
            expected_version=version,
            **payload,
        ),
        200,
    )


def review(lead, subject, person, candidate, url, *, start=0, verdict="unjustified"):
    act(lead, url, "nominate", start, candidate_id=candidate)
    act(subject, url, "approve", start + 1)
    accepted = act(person, url, "accept", start + 2)
    assert accepted["status"] == "under_review"
    return act(
        person, url, "resolve", start + 3, verdict=verdict, reason="Reasoned human assessment"
    )


def test_force_empty_technical_archive_and_voluntary_restoration(settings):
    with ExitStack() as stack:
        app, path, (lead, one, two, observer), (_, a, b, c), reports = prepare(stack, settings)
        group = create(lead, one, path, reports[0], [a], "group")
        old = require(one.get(group), 200)["admission_id"]
        remove(lead, one, group, a, "exclude")
        alone = require(lead.get(group), 200)
        assert not alone["hold"] and "open_private_dialogue" in alone["allowed_actions"]
        assert (
            write(
                lead, group + "/departures", "leave", expected_period=alone["admission_id"]
            ).status_code
            == 204
        )
        with app.state.auth.database.transaction() as repo:
            assert repo.connection.execute("SELECT state FROM discussions").fetchone() == (
                "restricted",
            )
        assert all(person.get(group).status_code == 404 for person in (lead, one, two, observer))
        for endpoint in ("/discussion-proposals", "/discussion-reopen-proposals"):
            require(
                write(
                    lead,
                    path + endpoint,
                    "blocked" + endpoint.lstrip("/"),
                    problem_id=reports[0],
                    invitee_ids=[b],
                    intent="propose_and_join",
                ),
                202,
            )
            assert require(two.get(path + "/discussion-proposals"), 200) == []
        url = case(one, path)
        assert review(lead, one, two, b, url)["hold"]
        require(
            write(
                lead,
                path + "/discussion-reopen-proposals",
                "no-subject",
                problem_id=reports[0],
                invitee_ids=[c],
                intent="propose_and_join",
            ),
            202,
        )
        assert require(observer.get(path + "/discussion-proposals"), 200) == []
        pending = invite(lead, one, path, reports[0], [a, c], "lawful-return", reopen=True)
        other = require(observer.get(path + "/discussion-proposals"), 200)[0]
        assert require(ballot(observer, path, other, "second-but-wrong"), 200)["state"] == "pending"
        assert observer.get(group).status_code == 404
        assert require(ballot(one, path, pending, "return"), 200)["state"] == "accepted"
        assert require(one.get(group), 200)["admission_id"] != old
        for person in (one, observer, lead):
            assert require(person.get(group + "/messages"), 200)["messages"] == []
        assert not require(one.get(url), 200)["hold"]
        assert two.get(group).status_code == 404


def test_moderation_role_change_preserves_dissent_and_rejects_old_lead(settings):
    with ExitStack() as stack:
        _, path, (lead, one, two, observer), (a, b, c, _), reports = prepare(stack, settings)
        group = create(lead, one, path, reports[0], [b], "chat")
        request = close(lead, group, "vote")
        require(ballot(lead, path, request, "against", "refuse"), 200)
        period = require(lead.get(group), 200)["admission_id"]
        assert lead.post(path + "/transfer-ownership", json={"member_id": b}).status_code == 200
        assert "remove" not in require(lead.get(group), 200)["allowed_actions"]
        assert (
            write(
                lead,
                group + "/removals",
                "without-authority",
                target_id=b,
                basis="communication",
                reason="Rejected",
                expected_period=require(one.get(group), 200)["admission_id"],
            ).status_code
            == 404
        )
        assert require(lead.get(group), 200)["admission_id"] == period
        remove(one, lead, group, a, "by-new-lead")
        assert require(one.get(group), 200)["hold"]
        url = case(lead, path)
        assert observer.get(url).status_code == 404
        assert lead.get(group).status_code == 404
        answer = review(one, lead, two, c, url, verdict="insufficient")
        assert answer["moderation_snapshot"]["recorded_dissent"]
        assert answer["moderation_snapshot"]["close_round_version"] is None
        assert answer["hold"]


def test_reviewer_preference_recusal_replacement_and_no_revival_by_renewing_membership(settings):
    with ExitStack() as stack:
        app, path, (lead, one, two, observer), (_, a, b, c), reports = prepare(stack, settings)
        mentor = stack.enter_context(browser(app))
        register(mentor, "advisor")
        preferred = joined(lead, mentor, path, "mentor")["id"]
        group = create(lead, one, path, reports[0], [a], "group")
        remove(lead, one, group, a, "exclude")
        url = case(one, path)
        item = require(one.get(url), 200)
        assert item["suggested_reviewer_id"] == preferred and item["reason"] is None
        nominated = act(one, url, "nominate", 0, candidate_id=preferred)
        assert nominated["candidate_id"] == preferred
        assert require(mentor.get(url), 200)["evidence"] is None
        assert write(mentor, url + "/recusals", "recuse", expected_version=1).status_code == 204
        assert mentor.get(url).status_code == 404
        assert require(lead.get(url), 200)["suggested_reviewer_id"] == b
        decision = review(lead, one, two, b, url, start=2, verdict="insufficient")
        assert decision["hold"] and decision["evidence"]["problem_open"]
        assert decision["evidence"]["moderation_bases"] == ["communication"]
        assert "group-internal" not in str(decision)
        assert act(one, url, "nominate", 6, candidate_id=c)["hold"]
        assert two.get(url).status_code == 404
        act(lead, url, "approve", 7)
        brief = act(observer, url, "accept", 8)
        assert brief["evidence"]["prior_verdicts"] == ["insufficient"]
        assert require(one.get(url), 200)["evidence"] is None
        assert lead.delete(path + "/members/" + c).status_code == 204
        assert observer.get(url).status_code == 404
        joined(lead, observer, path)
        assert observer.get(url).status_code == 404
        assert (
            write(
                observer,
                url + "/actions",
                "verdict",
                action="resolve",
                expected_version=9,
                verdict="justified",
                reason="No longer authorised",
            ).status_code
            == 404
        )
        assert require(lead.get(group), 200)["hold"]


def test_delegated_moderation_has_no_history_and_ends_on_revocation(settings):
    with ExitStack() as stack:
        app, path, people, (_, a, b, _), reports = prepare(stack, settings)
        lead, one, two, observer = people
        mentor = stack.enter_context(browser(app))
        register(mentor, "mentor")
        candidate = joined(lead, mentor, path, "mentor")["id"]
        left = create(lead, one, path, reports[0], [a], "first")
        right = create(lead, two, path, reports[1], [b], "second")
        governance = path + "/governance"
        assert activate_collective(people, governance)["status"] == "accepted"
        assert "remove" not in require(lead.get(left), 200)["allowed_actions"]
        grant = offer(
            lead,
            governance,
            "delegate",
            "delegate",
            {
                "scope": "coordinator",
                "recipient_id": candidate,
                "actions": ["moderate_discussion"],
                "expires_at": datetime.fromtimestamp(time() + 7200, UTC).isoformat(),
                "reason": "Limited moderation authority",
            },
        )
        approved = votes(people, governance, grant, ["yes"] * 4, "approve")
        address = governance + "/delegations/" + approved["result_ref"]

        def attempt(person, room, subject, target, key):
            return write(
                person,
                room + "/removals",
                key,
                expected_period=require(subject.get(room), 200)["admission_id"],
                target_id=target,
                basis="safety",
                reason="Reported safety concern",
            )

        assert attempt(mentor, left, one, a, "before").status_code in (403, 404)
        assert attempt(lead, left, one, a, "owner").status_code == 403
        accepted = require(command(mentor, address + "/accept", "accept", expected_version=1), 200)
        assert mentor.get(left + "/messages").status_code in (403, 404)
        assert attempt(mentor, left, one, a, "current").status_code == 204
        assert mentor.get(left).status_code in (403, 404)
        assert one.get(left).status_code == 404
        url = case(one, path)
        assert (
            write(
                one,
                url + "/actions",
                "self",
                action="nominate",
                candidate_id=candidate,
                expected_version=0,
            ).status_code
            == 409
        )
        require(
            command(mentor, address + "/revoke", "stop", expected_version=accepted["version"]), 200
        )
        assert attempt(mentor, right, two, b, "after").status_code in (403, 404)
        assert require(two.get(right), 200)["status"] == "active"
        assert require(observer.get(path + "/discussion-disputes"), 200) == []


@pytest.mark.parametrize(
    ("kind", "delay", "critical"),
    [("hackathon", 900, False), ("own", 86400, False), ("hackathon", 0, True)],
)
def test_private_reminder_once_for_current_reviewer_and_never_ends_hold(
    settings, kind, delay, critical
):
    with ExitStack() as stack:
        app, path, (lead, one, two, observer), (_, a, b, _), reports = prepare(stack, settings)
        database = app.state.auth.database
        project = path.split("/")[-1]
        group = create(lead, one, path, reports[0], [a], "group")
        if kind == "own" or critical:
            with database.transaction(write=True) as repo:
                if kind == "own":
                    repo.connection.execute(
                        "UPDATE projects SET data=json_set(data,'$.project_kind','own') WHERE id=?",
                        (project,),
                    )
                else:
                    repo.connection.execute(
                        """UPDATE tasks SET data=json_set(data,'$.priority','critical')
                         WHERE id=(SELECT task_id FROM task_blockers WHERE id=?)""",
                        (reports[0],),
                    )
        close(lead, group, "vote")
        remove(lead, one, group, a, "exclude")
        url = case(one, path)
        act(lead, url, "nominate", 0, candidate_id=b)
        act(one, url, "approve", 1)
        act(two, url, "accept", 2)
        kinds = {"moderation_reminder", "moderation_critical"}
        with database.transaction() as repo:
            at = repo.connection.execute(
                "SELECT max(occurred_at) FROM discussion_review_actions"
            ).fetchone()[0]
        if delay:
            hako_proactive.scan(database, settings, now=at + delay - 1)
            assert not notices(two, project, kinds)
        else:
            assert notices(two, project, kinds)[0]["severity"] == "critical"
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(
                pool.map(
                    lambda _: hako_proactive.scan(database, settings, now=at + delay), range(2)
                )
            )
        live = notices(two, project, kinds)
        assert len(live) == 1
        assert all(
            hidden not in str(live)
            for hidden in [url.split("/")[-1], group.split("/")[-1], "violation"]
        )
        assert all(not notices(person, project, kinds) for person in (lead, one, observer))
        assert require(lead.get(group), 200)["hold"]
        act(two, url, "resolve", 3, verdict="justified", reason="Verified")
        assert not notices(two, project, kinds) and not require(lead.get(group), 200)["hold"]


@pytest.mark.parametrize("changed", ["task", "technical", "roster"])
def test_stale_reopen_after_changed_facts(settings, changed):
    with ExitStack() as stack:
        app, path, (lead, one, two, _), (_, a, b, _), reports = prepare(stack, settings)
        group = create(lead, one, path, reports[0], [a], "group")
        ending = close(lead, group, "round")
        for person in (lead, one):
            require(ballot(person, path, ending, "yes"), 200)
        request = invite(lead, two, path, reports[0], [b], "invite", reopen=True)
        if changed == "roster":
            assert lead.delete(path + "/members/" + b).status_code == 204
            joined(lead, two, path)
        else:
            with app.state.auth.database.transaction(write=True) as repo:
                conn = repo.connection
                task, project = conn.execute(
                    "SELECT task_id,project_id FROM task_blockers WHERE id=?", (reports[0],)
                ).fetchone()
                if changed == "task":
                    conn.execute(
                        """UPDATE tasks SET data=json_set(data,'$.version',
                           json_extract(data,'$.version')+1)
                           WHERE id=?""",
                        (task,),
                    )
                else:
                    conn.execute(
                        """INSERT INTO technical_revisions
                           (id,project_id,resource_id,kind,version,state,author_id,created_at,data,reason)
                           SELECT 'r',?,'c','component',1,'approved',author_id,created_at,
                              json_object('task_ids',json_array(?)),'related revision'
                           FROM task_blockers WHERE id=?""",
                        (project, task, reports[0]),
                    )
        assert ballot(two, path, request, "too-late").status_code == (
            404 if changed == "roster" else 409
        )
        assert two.get(group).status_code == 404
        assert require(lead.get(group), 200)["status"] == "archived"
        assert require(one.get(group + "/messages"), 200)["messages"][0]["body"] == "group-internal"


def test_v41_upgrade_rollback_retains_chat_and_invalidates_only_unproven_pending_invites(
    settings, monkeypatch
):
    with monkeypatch.context() as legacy, ExitStack() as stack:
        legacy.setattr(store, "SCHEMA_VERSION", 40)
        app, path, (lead, one, two, _), (_, a, b, _), reports = prepare(stack, settings)
        db = app.state.auth.database
        group = create(lead, one, path, reports[0], [a], "group")
        pending = invite(lead, two, path, reports[1], [b], "other")
        cookies = one.cookies
    with monkeypatch.context() as faulty:
        faulty.setattr(
            store, "DISCUSSION_SAFETY_SCHEMA", (*store.DISCUSSION_SAFETY_SCHEMA, "INVALID SQL")
        )
        with pytest.raises(sqlite3.OperationalError):
            db.initialize()
    with db.transaction() as repo:
        c = repo.connection
        assert c.execute("PRAGMA user_version").fetchone() == (40,)
        assert not c.execute(
            "SELECT name FROM sqlite_schema WHERE name='discussion_admission_bases'"
        ).fetchall()
        assert c.execute(
            "SELECT state FROM discussion_proposals WHERE id=?", (pending["id"],)
        ).fetchone() == ("pending",)
    db.initialize()
    db.initialize()
    with browser(create_app(settings)) as restored:
        restored.cookies.update(cookies)
        assert (
            require(restored.get(group + "/messages"), 200)["messages"][0]["body"]
            == "group-internal"
        )
    with db.transaction() as repo:
        c = repo.connection
        assert c.execute(
            "SELECT state FROM discussion_proposals WHERE id=?", (pending["id"],)
        ).fetchone() == ("stale",)
        assert c.execute("PRAGMA user_version").fetchone() == (store.SCHEMA_VERSION,)
        assert c.execute("PRAGMA quick_check").fetchall() == [("ok",)]
        assert not c.execute("PRAGMA foreign_key_check").fetchall()
