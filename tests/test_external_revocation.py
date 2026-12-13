"""R-06/F-05. End-to-end local revocation at HTTP, queue and projection boundaries."""

import json
from unittest.mock import AsyncMock

import pytest
from test_auth import browser, register
from test_cases import manual
from test_conversations import get_history, messages, require, send, spaces
from test_external_processing import authorize_case, authorize_project, set_choice
from test_external_projection import choices, grant, own_consent, permit
from test_governance import command
from test_hako import Fake, enabled, review, run, start
from test_hako_dialogue import context, request, setup_dialogue, state_url
from test_lobby import joined
from test_memberships import create

from backend.ai.case_analysis import AnalysisReply
from backend.services import external_processing as processing
from backend.services import hako_dialogue
from backend.services.hako_worker import Worker


def synthetic(jobs, reply):
    return Worker(jobs, Fake(), offline_reply=reply, external_admission=processing.evidence)


def ask(client, url, key):
    source = require(send(client, url, key, f"Synthetic question {key}"), 201)
    return require(request(client, url, source, key), 202)


def export_history(client, path, key):
    exports = path + "/data/exports"
    ticket = require(
        command(
            client,
            exports,
            key,
            format="json",
            explicit_consent=True,
            sections=["personal_history"],
        ),
        201,
    )
    return f"{exports}/{ticket['export_id']}/download"


def published(client, url, job):
    state = require(client.get(state_url(url, job)))
    assert state["state"] == "succeeded" and state["response_id"]
    return state["response_id"]


def revoked(client, url, job):
    state = require(client.get(state_url(url, job)))
    assert state["state"] == "stale" and state["response_id"] is None


@pytest.mark.parametrize("kind", ["private", "team"])
def test_revocation_removes_external_and_transitive_answers_without_restoring_old_rights(
    settings, monkeypatch, kind
):
    # The third turn can only see the intermediate answer, never the first one.
    monkeypatch.setattr(hako_dialogue, "HISTORY_LIMIT", 1)
    app, jobs, reply, local = setup_dialogue(settings)
    remote = synthetic(jobs, reply)
    with browser(app) as lead, browser(app) as peer:
        register(lead, "lead")
        register(peer, "peer")
        path = create(lead)
        joined(lead, peer, path)
        url = messages(path, spaces(lead, path)[kind])
        permit(lead, path)
        own_consent(lead, path)
        texts = ["Scoped original material", "Intermediate derivation", "Indirect derivation"]
        jobs_in_order, ids = [], []
        for i, body in enumerate(texts):
            job = ask(lead, url, f"step-{i}")
            if not i:
                grant(lead, path, job)
            reply.return_value = AnalysisReply(json.dumps({"body": body}))
            assert run(local if i else remote)
            history = context(reply.await_args.args[0])["history"]
            assert [entry["body"] for entry in history] == ([texts[i - 1]] if i else [])
            jobs_in_order.append(job)
            ids.append(published(lead, url, job))
        root = jobs_in_order[0]
        with jobs.database.transaction() as repo:
            row = repo.connection.execute(
                "SELECT external_seal FROM ai_jobs WHERE id=?", (root["id"],)
            ).fetchone()
            for item in jobs_in_order[1:]:
                raw = repo.connection.execute(
                    "SELECT input FROM ai_jobs WHERE id=?", (item["id"],)
                ).fetchone()[0]
                assert json.loads(raw)["external_dependencies"] == [[root["id"], row[0]]]
                assert not any(t in raw for t in texts)
        cursor = get_history(lead, url, limit=1)["next_cursor"]
        assert cursor
        child = require(send(lead, url, "quote", "Separate human note", reply_to=ids[-1]), 201)
        assert child["reply_to"] == ids[-1]
        if kind == "private":
            download = export_history(lead, path, "before")
            initial = require(lead.get(download))["personal_history"]
            assert all(t in str(initial) for t in texts)
            assert peer.get(download).status_code == 404
        else:
            assert all(t in str(get_history(peer, url)) for t in texts)
        assert own_consent(lead, path, version=1, allow=False)["status"] == "refused"
        for item in jobs_in_order:
            revoked(lead, url, item)
        for reader in [lead, peer] if kind == "team" else [lead]:
            page = get_history(reader, url)
            assert len(page["messages"]) == 4
            assert all(
                m["author_kind"] == "participant" and not m["reply_to"] for m in page["messages"]
            )
            assert all(t not in str(page) for t in ids + texts)
            response = send(reader, url, "quote-denied", "Not allowed", reply_to=ids[-1])
            assert response.status_code == 404 and ids[-1] not in response.text
        assert lead.get(url, params={"cursor": cursor}).status_code == 409
        if kind == "private":
            assert lead.get(download).status_code == 409
            data = require(lead.get(export_history(lead, path, "after")))
            assert all(t not in str(data) for t in ids + texts)
        assert own_consent(lead, path, version=2)["status"] == "allowed"
        replacement = ask(lead, url, "replacement")
        grant(lead, path, replacement, key="new-approval")
        reply.return_value = AnalysisReply('{"body":"New authorized answer"}')
        assert run(remote) and published(lead, url, replacement) not in ids
        for item in jobs_in_order:
            revoked(lead, url, item)
        assert all(t not in str(get_history(lead, url)) for t in ids + texts)
        assert all(t not in str(context(reply.await_args.args[0])) for t in texts)
        if kind == "private":
            assert lead.get(download).status_code == 409


@pytest.mark.parametrize("change", ["withdraw", "missing_receipt", "tampered_input", "expired"])
def test_published_scoped_result_is_unavailable_without_current_evidence(
    settings, monkeypatch, change
):
    app, jobs, _, _ = setup_dialogue(settings)
    fake = AsyncMock(return_value=AnalysisReply('{"body":"Published synthetic content"}'))
    with browser(app) as lead:
        register(lead, "lead")
        path = create(lead)
        url = messages(path, spaces(lead, path)["private"])
        permit(lead, path)
        own_consent(lead, path)
        job = ask(lead, url, "read")
        grant(lead, path, job)
        assert run(synthetic(jobs, fake))
        response_id = published(lead, url, job)
        if change == "withdraw":
            set_choice(lead, choices(path, job), "withdraw", version=1, allow=False)
        elif change == "expired":
            now = processing.time()
            monkeypatch.setattr(processing, "time", lambda: now + 3601)
        else:
            with jobs.database.transaction(write=True) as repo:
                conn = repo.connection
                if change == "missing_receipt":
                    conn.execute(
                        "DELETE FROM external_processing_receipts WHERE job_id=?", (job["id"],)
                    )
                else:
                    conn.execute(
                        "UPDATE ai_jobs SET input=json_set(input,'$.epoch',-1) WHERE id=?",
                        (job["id"],),
                    )
        revoked(lead, url, job)
        assert response_id not in str(get_history(lead, url))
        follow = ask(lead, url, "later")
        claimed = jobs.claim(dialogue=True)
        assert claimed[0] == follow["id"]
        assert "Published synthetic content" not in jobs.context(*claimed).text


def test_withdrawn_proposal_cannot_be_applied_or_selected_by_cache_after_regrant(settings):
    app, _ = enabled(settings)
    jobs = app.state.hako_jobs
    fake = Fake()
    worker = Worker(jobs, fake, external_admission=processing.evidence)
    with browser(app) as lead:
        register(lead, "lead")
        path = create(lead)
        case = manual(lead, path)
        authorize_project(lead, path)
        source = authorize_case(lead, path, case)
        first = require(start(lead, path, case), 202)
        assert run(worker)
        proposals = path + "/proposals"
        (proposal,) = require(lead.get(proposals))
        url = proposals + "/" + proposal["id"]
        require(lead.get(url))
        set_choice(lead, source, "revoke", version=1, allow=False)
        for repeat in range(2):
            assert require(lead.get(proposals)) == []
            assert lead.get(url).status_code == review(lead, path, proposal).status_code == 404
            if not repeat:
                set_choice(lead, source, "regrant", version=2)
        second = require(start(lead, path, case, key="fresh"), 202)
        assert second["id"] != first["id"] and second["state"] == "queued"
        assert run(Worker(jobs, Fake(), external_admission=processing.evidence))
        (new,) = require(lead.get(proposals))
        assert new["id"] != proposal["id"] and lead.get(url).status_code == 404


def test_temporary_audience_change_does_not_restore_exported_team_answer(settings):
    app, jobs, reply, _ = setup_dialogue(settings)
    with browser(app) as lead, browser(app) as newcomer:
        register(lead, "lead")
        register(newcomer, "newcomer")
        path = create(lead)
        url = messages(path, spaces(lead, path)["team"])
        permit(lead, path)
        own_consent(lead, path)
        job = ask(lead, url, "roster")
        grant(lead, path, job)
        assert run(synthetic(jobs, reply))
        response = published(lead, url, job)
        guest = joined(lead, newcomer, path)
        revoked(lead, url, job)
        assert response not in str(get_history(newcomer, url))
        assert lead.delete(path + "/members/" + guest["id"]).status_code == 204
        revoked(lead, url, job)
        assert response not in str(get_history(lead, url))


def test_external_group_quote_disappears_from_archive_and_derived_results(settings):
    from contextlib import ExitStack

    from test_discussion_dialogue import group_message
    from test_group_lineage import arrange, result, share
    from test_group_lineage import request as summary
    from test_problem_conflict import ballot, close

    with ExitStack() as stack:
        _, jobs, fake, _, path, group, (lead, member, outsider), ids = arrange(stack, settings)
        joined(lead, outsider, path)
        quote, _ = share(member, path, group, ids)
        question = group_message(lead, group, "q", "Summarize the selected fragment")
        job = require(summary(lead, group, question, [quote]), 202)
        permit(lead, path)
        for contributor in (lead, member):
            own_consent(contributor, path)
            grant(contributor, path, job)
        assert run(synthetic(jobs, fake))
        response = published(lead, group + "/messages", job)
        first = require(result(member, group, ids, "first", response), 201)
        close_request = close(lead, group, "archive")
        for client in (lead, member):
            require(ballot(client, path, close_request, "vote"))
        assert require(lead.get(group))["status"] == "archived"
        assert require(member.get(group + "/results")) == [first]
        set_choice(member, choices(path, job), "withdraw", version=1, allow=False)
        for reader in (lead, member):
            assert require(reader.get(group + "/results")) == []
            assert response not in reader.get(group + "/messages").text
            assert reader.get(group + "/results/" + first["id"]).status_code == 404
        assert outsider.get(choices(path, job)).status_code == 404
        assert outsider.get(group + "/messages").status_code == 404
        revoked(lead, group + "/messages", job)


@pytest.mark.parametrize("reason", ["withdraw", "expire"])
def test_unavailable_external_assessment_cannot_be_reused_in_critical_decision(
    settings, monkeypatch, reason
):
    from test_execution import materialize
    from test_planning import enabled as planning_enabled
    from test_results import move, verdict, write
    from test_verification import CriticalFake, critical_plan, prepare

    app, _ = planning_enabled(settings)
    jobs = app.state.hako_jobs
    with browser(app) as lead, browser(app) as reviewer:
        register(lead, "lead")
        user = register(reviewer, "reviewer").json()
        path, _, (task, _) = materialize(
            lead, member=reviewer, change=critical_plan(lead, user["id"])
        )
        url, result, criterion, material = prepare(lead, path, task)
        critical = result + "/critical-review"
        job = require(write(lead, critical, "queued", expected_version=5), 202)
        permit(lead, path, "result_review")
        own_consent(lead, path, "result_review")
        grant(lead, path, job)
        assert run(Worker(jobs, CriticalFake(), external_admission=processing.evidence))
        original = require(reviewer.get(critical))
        assert original["state"] == "completed"
        proposal = original["proposal_id"]
        verdict(
            reviewer,
            result,
            5,
            criterion,
            evidence=[material],
            verification_kind="documented_check",
        ).raise_for_status()
        sign = dict(
            proposal_id=proposal,
            addressed_findings={criterion: "Review-specific finding"},
            limitations=["Observed during review"],
        )
        require(write(reviewer, critical + "/decisions", "sign", expected_version=6, **sign), 201)
        assert proposal in str(require(reviewer.get(critical))["human_decision"])
        if reason == "withdraw":
            set_choice(lead, choices(path, job), "withdraw", version=1, allow=False)
        else:
            now = processing.time()
            monkeypatch.setattr(processing, "time", lambda: now + 3601)
        for reader in (lead, reviewer):
            after = require(reader.get(critical))
            assert proposal not in str(after)
            assert all(
                t not in str(after) for t in ("Reproduce locally", "Review-specific finding")
            )
            assert not after.get("result") and not after.get("human_decision")
        assert move(reviewer, url, "complete", 7, result).status_code == 409
        assert move(reviewer, url, "complete", 7, result, critical_review=sign).status_code == 409
        manual_review = dict(
            manual_reason="External assessment no longer authorized",
            limitations=["Independently checked"],
        )
        assert (
            require(move(reviewer, url, "complete", 7, result, critical_review=manual_review))[
                "status"
            ]
            == "done"
        )


def test_removed_contributor_can_withdraw_but_cannot_probe_closed_group_job(settings):
    from contextlib import ExitStack
    from uuid import uuid4

    from test_discussion_dialogue import group_message
    from test_group_lineage import arrange, share
    from test_group_lineage import request as summary
    from test_problem_conflict import remove

    with ExitStack() as stack:
        _, jobs, _, _, path, group, (lead, member, _), ids = arrange(stack, settings)
        quote, _ = share(member, path, group, ids)
        question = group_message(lead, group, "q", "Summarize the specified fragment")
        job = require(summary(lead, group, question, [quote]), 202)
        permit(lead, path)
        for contributor in (lead, member):
            own_consent(contributor, path)
            grant(contributor, path, job)
        endpoint = choices(path, job)
        claimed = jobs.claim(dialogue=True)
        prepared = jobs.context(*claimed, external=True)
        assert prepared.pinned_grant
        remove(lead, member, group, ids[1], "remove")
        denied = member.get(endpoint)
        absent = member.get(choices(path, {"id": str(uuid4())}))
        assert denied.status_code == absent.status_code == 404 and denied.json() == absent.json()
        assert require(member.get(path + "/external-processing/projections")) == []
        assert jobs.reserve(*claimed, False, prepared=prepared) is None
        receipt = set_choice(member, endpoint, "withdraw", version=1, allow=False)
        assert not receipt["own_material"] and not receipt["sections"]
        assert member.get(endpoint).status_code == 404
