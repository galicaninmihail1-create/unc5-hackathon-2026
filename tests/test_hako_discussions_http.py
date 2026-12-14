import pytest
from test_auth import browser, register
from test_discussions import work_issue
from test_execution import add, materialize, resolve
from test_lobby import joined
from test_planning import create_app
from test_sync import feed, snapshot
from test_verification import require


def write(client, path, key, **data):
    return client.post(path, headers={"Idempotency-Key": key}, json=data)


def test_group_http_round_trip_and_revoked_history(settings):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as member, browser(app) as stranger:
        register(lead, "lead")
        register(member, "member")
        register(stranger, "stranger")
        path, task_url, issue = work_issue(lead, member)
        by_user = require(lead.get(path + "/members"), 200)
        target = next(row["id"] for row in by_user if row["role"] == "member")
        joined(lead, stranger, path)
        cursor = snapshot(stranger, path)["cursor"]
        proposals = path + "/discussion-proposals"

        response = lead.post(proposals, json={"problem_id": issue, "invitee_ids": [target]})
        assert response.status_code == 422
        command = {"problem_id": issue, "invitee_ids": [target], "intent": "propose_and_join"}
        receipt = require(write(lead, proposals, "create", **command), 202)
        assert receipt["status"] == "received"
        assert require(write(lead, proposals, "create", **command), 202) == receipt
        assert require(lead.get(path + "/discussions"), 200) == []
        assert require(stranger.get(proposals), 200) == []
        received = require(member.get(proposals), 200)
        assert len(received) == 1
        item = received[0]
        votes = proposals + "/" + item["id"] + "/decisions"
        ballot = {
            "semantic_version": item["version"],
            "expected_decision_version": 0,
            "action": "accept",
        }
        accepted = require(write(member, votes, "accept", **ballot), 200)
        assert require(write(member, votes, "accept", **ballot), 200) == accepted
        group = path + "/discussions/" + accepted["discussion_id"]
        hidden = stranger.get(group)
        assert hidden.status_code == 404 and "discussion_id" not in hidden.text
        lead_view = require(lead.get(group), 200)
        own = require(member.get(group), 200)
        original = require(
            write(
                lead,
                group + "/messages",
                "message",
                body="A private group message",
                expected_period=lead_view["admission_id"],
            ),
            201,
        )
        assert require(member.get(group + "/messages"), 200)["messages"][0]["id"] == original["id"]
        assert feed(stranger, path, cursor)["events"] == []

        close = require(
            write(
                lead,
                group + "/close-proposals",
                "close",
                expected_roster_version=lead_view["version"],
            ),
            201,
        )
        ending = proposals + "/" + close["id"] + "/decisions"
        for voter in (lead, member):
            require(write(voter, ending, "close-vote", **ballot), 200)
        assert require(member.get(group), 200)["status"] == "archived"
        assert require(lead.get(task_url), 200)["status"] == "blocked"
        assert (
            write(
                member,
                group + "/messages",
                "after",
                body="Forbidden",
                expected_period=own["admission_id"],
            ).status_code
            == 409
        )
        assert (
            write(
                member, group + "/departures", "leave", expected_period=own["admission_id"]
            ).status_code
            == 204
        )
        assert member.get(group + "/messages").status_code == 404


def test_private_mini_http_reuses_message_history(settings):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as other:
        register(lead, "lead")
        register(other, "other")
        path, approved, (task, _) = materialize(lead)
        joined(lead, other, path)
        root = path + "/mini-dialogues"
        payload = {"task_id": task["id"], "expected_source_version": approved["version"]}
        question = require(write(lead, root, "question", **payload), 201)
        assert require(write(lead, root, "question", **payload), 201) == question
        assert require(lead.get(root), 200) == [question]
        assert require(other.get(root), 200) == []
        action = root + "/" + question["question_id"] + "/actions"
        body = {"action": "answer", "expected_state_version": 1, "body": "I reviewed the test log"}
        assert write(other, action, "response", **body).status_code == 404
        answer = require(write(lead, action, "response", **body), 200)
        assert answer["state"] == "answered"
        assert require(write(lead, action, "response", **body), 200) == answer
        history = require(lead.get(path + "/threads/" + question["thread_id"] + "/messages"), 200)
        assert history["messages"][0]["reply_to"] == question["question_id"]


@pytest.mark.parametrize("verdict", ["justified", "insufficient", "unjustified"])
def test_moderation_verdict_requires_bilateral_approval_and_independent_acceptance(
    settings, verdict
):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as member, browser(app) as mentor:
        leader = register(lead, "lead").json()
        register(member, "member")
        register(mentor, "mentor")
        path, _, issue = work_issue(lead, member)
        mentor_id = joined(lead, mentor, path, "mentor")["id"]
        membership = require(lead.get(path + "/members"), 200)
        leader_id = next(item["id"] for item in membership if item["user_id"] == leader["id"])
        target_id = next(item["id"] for item in membership if item["role"] == "member")
        proposals = path + "/discussion-proposals"
        require(
            write(
                lead,
                proposals,
                "create",
                problem_id=issue,
                invitee_ids=[target_id],
                intent="propose_and_join",
            ),
            202,
        )
        proposal = require(member.get(proposals), 200)[0]
        accepted = require(
            write(
                member,
                proposals + "/" + proposal["id"] + "/decisions",
                "accept",
                semantic_version=1,
                expected_decision_version=0,
                action="accept",
            ),
            200,
        )
        group = path + "/discussions/" + accepted["discussion_id"]
        invitation_url = group + "/invitations"
        admissions = {
            row["membership_id"]: row["admission_id"]
            for row in require(lead.get(group + "/members"), 200)
        }
        require(
            write(
                lead,
                group + "/messages",
                "old-history",
                body="Before removal",
                expected_period=admissions[leader_id],
            ),
            201,
        )
        before_removal = require(lead.get(group), 200)
        require(
            write(
                lead,
                group + "/close-proposals",
                "pending-close",
                expected_roster_version=before_removal["version"],
            ),
            201,
        )
        target_period = next(
            row["admission_id"]
            for row in require(lead.get(group + "/members"), 200)
            if row["membership_id"] == target_id
        )
        result = write(
            lead,
            group + "/removals",
            "remove",
            basis="safety",
            expected_period=target_period,
            target_id=target_id,
            reason="Verified safety concern",
        )
        assert result.status_code == 204, result.text
        assert member.get(group + "/messages").status_code == 404
        assert mentor.get(group + "/messages").status_code in {403, 404}
        assert require(lead.get(group), 200)["hold"] is True
        invitation = {
            "member_id": target_id,
            "expected_roster_version": require(lead.get(group), 200)["version"],
        }
        assert write(lead, invitation_url, "while-held", **invitation).status_code == 409
        assert require(member.get(proposals), 200) == []

        disputes = path + "/discussion-disputes"
        item = require(member.get(disputes), 200)[0]
        dispute = disputes + "/" + item["dispute_id"]
        action = dispute + "/actions"
        assert item["reason"] is None and "discussion_id" not in item
        assert (
            write(
                lead,
                action,
                "invalid-candidate",
                action="nominate",
                candidate_id=leader_id,
                expected_version=0,
            ).status_code
            == 409
        )
        require(
            write(
                lead,
                action,
                "nominate",
                action="nominate",
                candidate_id=mentor_id,
                expected_version=0,
            ),
            200,
        )
        assert (
            write(mentor, action, "too-early", action="accept", expected_version=1).status_code
            == 403
        )
        require(write(member, action, "approve", action="approve", expected_version=1), 200)
        reviewer_view = require(
            write(mentor, action, "accept", action="accept", expected_version=2), 200
        )
        assert reviewer_view["reason"] == "safety: Verified safety concern"
        audit = reviewer_view["moderation_snapshot"]
        assert audit["automatic_hold"] and audit["close_round_version"] == 1
        assert audit["roster_version"] == before_removal["version"]
        assert audit["close_ballots"]["unanswered"] == 2
        assert mentor.get(group + "/messages").status_code in {403, 404}
        assert (
            write(
                lead,
                action,
                "self-verdict",
                action="resolve",
                expected_version=3,
                verdict="justified",
                reason="Self-approved",
            ).status_code
            == 403
        )
        final = require(
            write(
                mentor,
                action,
                "verdict",
                action="resolve",
                expected_version=3,
                verdict=verdict,
                reason="Independent review",
            ),
            200,
        )
        assert final["hold"] is (verdict != "justified")
        assert require(lead.get(group), 200)["status"] == "active"
        assert member.get(group).status_code == 404
        invitation["expected_roster_version"] = require(lead.get(group), 200)["version"]
        fresh = write(lead, invitation_url, "fresh-invitation", **invitation)
        if verdict != "unjustified":
            assert fresh.status_code == 409
            assert require(member.get(proposals), 200) == []
        else:
            require(fresh, 202)
            new = require(member.get(proposals), 200)[0]
            assert new["id"] != proposal["id"]
            require(
                write(
                    member,
                    proposals + "/" + new["id"] + "/decisions",
                    "fresh-accept",
                    semantic_version=new["version"],
                    expected_decision_version=new["decision_version"],
                    action="accept",
                ),
                200,
            )
            assert require(member.get(group + "/messages"), 200)["messages"] == []
        if verdict == "insufficient":
            statement = require(
                write(
                    member,
                    action,
                    "objection",
                    action="object",
                    expected_version=final["version"],
                    reason="Additional verified context",
                ),
                200,
            )
            assert statement["hold"]
            assert require(lead.get(dispute), 200)["materials"] == []
            replacement = require(
                write(
                    lead,
                    action,
                    "new-round",
                    action="nominate",
                    candidate_id=mentor_id,
                    expected_version=statement["version"],
                ),
                200,
            )
            assert replacement["status"] == "appointment_pending"
            assert replacement["hold"]
            assert "resolve" not in require(mentor.get(dispute), 200)["allowed_actions"]
            assert require(mentor.get(dispute), 200)["materials"] == []


def test_parallel_ballots_identify_distinct_work_problems(settings):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as member, browser(app) as observer:
        register(lead, "lead")
        register(member, "member")
        register(observer, "observer")
        path, task_url, issue = work_issue(lead, member)
        target = next(
            row["id"]
            for row in require(lead.get(path + "/members"), 200)
            if row["role"] == "member"
        )
        joined(lead, observer, path)
        card = require(add(lead, task_url, 3, "Need a test dataset", key="second-blocker"), 200)
        second = next(row["id"] for row in card["execution"]["blockers"] if row["id"] != issue)
        proposals = path + "/discussion-proposals"
        receipts = {
            problem: require(
                write(lead, proposals, key, problem_id=problem, invitee_ids=[target]), 202
            )["request_ref"]
            for problem, key in [(issue, "issue-one"), (second, "issue-two")]
        }
        assert len(set(receipts.values())) == 2
        author_views = require(lead.get(proposals), 200)
        assert {p["problem"]["id"]: p["request_ref"] for p in author_views} == receipts
        views = require(member.get(proposals), 200)
        assert {p["problem"]["description"] for p in views} == {
            "Need a compatible contract",
            "Need a test dataset",
        }
        assert all(p["request_ref"] is None and target in p["proposed_member_ids"] for p in views)
        assert all("accept" in p["allowed_decisions"] for p in views)
        assert require(observer.get(proposals), 200) == []
        assert observer.get(proposals + "/" + views[0]["id"]).status_code == 404


def test_observation_keeps_episode_and_confirmed_recurrence_preserves_identity(settings):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as member:
        register(lead, "lead")
        register(member, "member")
        _, task_url, issue = work_issue(lead, member)
        episodes = task_url + "/blockers/"
        endpoint = episodes + issue + "/observations"
        data = {"expected_version": 3, "observation": "The original error persists"}
        same = require(write(lead, endpoint, "repeat", relationship="same_episode", **data), 200)
        assert [row["id"] for row in same["execution"]["blockers"]] == [issue]
        assert (
            write(
                lead,
                endpoint,
                "open",
                relationship="confirmed_recurrence",
                **(data | {"expected_version": same["version"]}),
            ).status_code
            == 409
        )
        cleared = require(resolve(lead, task_url, issue, same["version"]), 200)
        recurrence = {
            "expected_version": cleared["version"],
            "observation": "Reproduced after fix",
            "relationship": "confirmed_recurrence",
        }
        result = require(write(lead, endpoint, "recurrence", **recurrence), 200)
        assert require(write(lead, endpoint, "recurrence", **recurrence), 200) == result
        new = result["execution"]["blockers"][0]["id"]
        assert new != issue
        assert require(member.get(episodes + new + "/episode"), 200) == {
            "episode_id": new,
            "canonical_id": issue,
            "previous_id": issue,
            "resolved": False,
        }
        assert (
            write(
                lead,
                endpoint,
                "double",
                **(
                    recurrence
                    | {
                        "expected_version": result["version"],
                    }
                ),
            ).status_code
            == 409
        )


def test_summary_revision_checks_predecessor_visibility_before_conflict(settings):
    from uuid import uuid4

    app = create_app(settings)
    with browser(app) as lead, browser(app) as member:
        register(lead, "lead")
        register(member, "member")
        path, _, issue = work_issue(lead, member)
        people = {row["role"]: row["id"] for row in require(lead.get(path + "/members"), 200)}
        proposals = path + "/discussion-proposals"
        require(
            write(
                lead,
                proposals,
                "proposal",
                problem_id=issue,
                invitee_ids=[people["member"]],
                intent="propose_and_join",
            ),
            202,
        )
        ballot = require(member.get(proposals), 200)[0]
        accepted = require(
            write(
                member,
                proposals + "/" + ballot["id"] + "/decisions",
                "vote",
                semantic_version=1,
                expected_decision_version=0,
                action="accept",
            ),
            200,
        )
        group = path + "/discussions/" + accepted["discussion_id"]
        scope = require(lead.get(group), 200)
        message = require(
            write(
                lead,
                group + "/messages",
                "source",
                body="Shared evidence",
                expected_period=scope["admission_id"],
            ),
            201,
        )
        base = {
            "body": "Summary revision",
            "sources": [{"kind": "message", "id": message["id"]}],
            "expected_roster_version": scope["version"],
        }
        endpoint = group + "/results"
        lead_body = base | {"recipient_ids": [people["teamlead"]]}
        initial = require(write(lead, endpoint, "initial", **lead_body), 201)
        revise = lead_body | {"supersedes": initial["id"]}
        require(write(lead, endpoint, "revision", **revise), 201)
        assert write(lead, endpoint, "competing", **revise).status_code == 409
        member_body = base | {"recipient_ids": [people["member"]]}
        hidden = write(member, endpoint, "hidden", supersedes=initial["id"], **member_body)
        absent = write(member, endpoint, "absent", supersedes=str(uuid4()), **member_body)
        assert hidden.status_code == absent.status_code == 404
        assert hidden.json()["error"] == absent.json()["error"]


def test_deleted_project_does_not_restore_group_by_replaying_write(settings):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as member:
        register(lead, "lead")
        register(member, "member")
        path, _, issue = work_issue(lead, member)
        roster = require(lead.get(path + "/members"), 200)
        target = next(item["id"] for item in roster if item["role"] == "member")
        proposals = path + "/discussion-proposals"
        require(
            write(
                lead,
                proposals,
                "create",
                problem_id=issue,
                invitee_ids=[target],
                intent="propose_and_join",
            ),
            202,
        )
        election = require(member.get(proposals), 200)[0]
        accepted = require(
            write(
                member,
                proposals + "/" + election["id"] + "/decisions",
                "accept",
                semantic_version=1,
                expected_decision_version=0,
                action="accept",
            ),
            200,
        )
        group = path + "/discussions/" + accepted["discussion_id"]
        period = require(member.get(group), 200)["admission_id"]
        payload = {"body": "Original message", "expected_period": period}
        require(write(member, group + "/messages", "msg", **payload), 201)
        deleted = lead.delete(path)
        assert deleted.status_code == 204, deleted.text
        assert write(member, group + "/messages", "msg", **payload).status_code == 404
        assert member.get(group + "/messages").status_code == 404
        with app.state.auth.database.transaction() as repo:
            assert repo.connection.execute("SELECT COUNT(*) FROM discussions").fetchone()[0] == 0
            assert not repo.connection.execute("PRAGMA foreign_key_check").fetchall()


def test_http_task_package_is_private_and_expires(settings, monkeypatch):
    from backend.api import hako_packages

    app = create_app(settings)
    with browser(app) as lead, browser(app) as member:
        register(lead, "lead")
        register(member, "member")
        path, _, (task, _) = materialize(lead)
        joined(lead, member, path)
        endpoint = path + "/work-packages"
        monkeypatch.setattr(hako_packages, "time", lambda: 1_800_000_000)
        data = {"task_id": task["id"], "tool": " Claude Code "}
        package = require(lead.post(endpoint, json=data), 200)
        assert package["manifest"]["target"] == "claude-code"
        address = endpoint + "/" + package["package_id"]
        assert require(lead.get(address), 200) == package
        assert member.get(address).status_code == 404
        download = address + "/download"
        version = {"version": package["version"]}
        exported = lead.get(download, params=version)
        assert require(exported, 200) == package
        assert exported.headers["cache-control"] == "no-store"
        assert exported.headers["content-disposition"].startswith("attachment;")
        assert member.get(download, params=version).status_code == 404
        assert lead.get(download, params={"version": version["version"] + 1}).status_code == 409
        monkeypatch.setattr(hako_packages, "time", lambda: package["expires_at"])
        expired = lead.get(address)
        assert expired.status_code == 409
        assert expired.json()["error"]["code"] == "package_expired"
        assert require(lead.get(endpoint), 200) == []
        assert member.get(download, params=version).status_code == 404
        assert lead.get(download, params=version).status_code == 409


def test_revision_invalidates_previous_agreement_without_activating_group(settings):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as member:
        register(lead, "lead")
        register(member, "member")
        path, _, issue = work_issue(lead, member)
        roster = require(lead.get(path + "/members"), 200)
        target = next(item["id"] for item in roster if item["role"] == "member")
        proposals = path + "/discussion-proposals"
        require(write(lead, proposals, "propose", problem_id=issue, invitee_ids=[target]), 202)
        election = require(member.get(proposals), 200)[0]
        address = proposals + "/" + election["id"]
        first = {"semantic_version": 1, "expected_decision_version": 0, "action": "accept"}
        assert (
            require(write(member, address + "/decisions", "accept", **first), 200)["state"]
            == "pending"
        )
        # A retry with an identical audience and intent is not a new election.
        unchanged = lead.patch(
            address,
            headers={"Idempotency-Key": "same"},
            json={"expected_version": 1, "invitee_ids": [target], "intent": "propose"},
        )
        assert require(unchanged, 200)["version"] == 1
        assert require(member.get(address), 200)["decision"] == "accept"
        changed = lead.patch(
            address,
            headers={"Idempotency-Key": "revise"},
            json={"expected_version": 1, "invitee_ids": [target], "intent": "propose_and_join"},
        )
        assert require(changed, 200)["version"] == 2
        assert write(member, address + "/decisions", "stale", **first).status_code == 409
        assert require(member.get(path + "/discussions"), 200) == []
        second = first | {"semantic_version": 2}
        assert (
            require(write(member, address + "/decisions", "new", **second), 200)["state"]
            == "accepted"
        )


def test_close_and_message_conflict_uses_committed_archive_boundary(settings):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    app = create_app(settings)
    with browser(app) as lead, browser(app) as member:
        register(lead, "lead")
        register(member, "member")
        path, _, issue = work_issue(lead, member)
        roster = require(lead.get(path + "/members"), 200)
        target = next(item["id"] for item in roster if item["role"] == "member")
        proposals = path + "/discussion-proposals"
        require(
            write(
                lead,
                proposals,
                "propose",
                problem_id=issue,
                invitee_ids=[target],
                intent="propose_and_join",
            ),
            202,
        )
        election = require(member.get(proposals), 200)[0]
        ballot = {"semantic_version": 1, "expected_decision_version": 0, "action": "accept"}
        receipt = require(
            write(member, proposals + "/" + election["id"] + "/decisions", "accept", **ballot), 200
        )
        group = path + "/discussions/" + receipt["discussion_id"]
        current = require(lead.get(group), 200)
        close = require(
            write(
                lead,
                group + "/close-proposals",
                "close",
                expected_roster_version=current["version"],
            ),
            201,
        )
        close_vote = proposals + "/" + close["id"] + "/decisions"
        require(write(lead, close_vote, "close", **ballot), 200)
        barrier = Barrier(2)

        def post_message():
            barrier.wait(timeout=5)
            return write(
                lead,
                group + "/messages",
                "racing-message",
                body="Last input",
                expected_period=current["admission_id"],
            )

        def finish():
            barrier.wait(timeout=5)
            return write(member, close_vote, "close", **ballot)

        with ThreadPoolExecutor(max_workers=2) as pool:
            message = pool.submit(post_message)
            archive = pool.submit(finish)
            assert require(archive.result(timeout=10), 200)["state"] == "accepted"
            message = message.result(timeout=10)
        assert message.status_code in (201, 409)
        stored = require(member.get(group + "/messages"), 200)["messages"]
        if message.status_code == 201:
            assert [entry["id"] for entry in stored] == [message.json()["id"]]
        else:
            assert stored == []
        assert require(lead.get(group), 200)["status"] == "archived"


def test_moderation_objection_holds_and_invalidates_the_live_close_round(settings):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as member, browser(app) as outsider:
        register(lead, "lead")
        register(member, "member")
        register(outsider, "other")
        path, _, issue = work_issue(lead, member)
        target = next(
            row["id"]
            for row in require(lead.get(path + "/members"), 200)
            if row["role"] == "member"
        )
        proposals = path + "/discussion-proposals"
        require(
            write(
                lead,
                proposals,
                "start",
                problem_id=issue,
                invitee_ids=[target],
                intent="propose_and_join",
            ),
            202,
        )
        received = require(member.get(proposals), 200)[0]
        accepted = require(
            write(
                member,
                f"{proposals}/{received['id']}/decisions",
                "accept",
                semantic_version=1,
                expected_decision_version=0,
                action="accept",
            ),
            200,
        )
        group = path + "/discussions/" + accepted["discussion_id"]
        period = require(member.get(group), 200)["admission_id"]
        cursor = snapshot(member, path)["cursor"]
        assert (
            write(
                lead,
                group + "/removals",
                "remove",
                basis="communication",
                expected_period=period,
                target_id=target,
                reason="Documented violation",
            ).status_code
            == 204
        )
        assert not require(lead.get(group), 200)["hold"]
        assert member.get(group + "/messages").status_code == 404
        notices = feed(member, path, cursor)["events"]
        assert [event["kind"] for event in notices] == ["chat_changed"]
        assert notices[0]["object_id"] is None
        view = require(lead.get(group), 200)
        round_ = require(
            write(
                lead, group + "/close-proposals", "close", expected_roster_version=view["version"]
            ),
            201,
        )
        disputes = path + "/discussion-disputes"
        case = require(member.get(disputes), 200)[0]
        assert not case["hold"] and case["moderation_snapshot"] is None
        review = disputes + "/" + case["dispute_id"]
        assert outsider.get(review).status_code == 404
        dispute = require(
            write(
                member,
                review + "/actions",
                "object",
                action="object",
                expected_version=0,
                reason="I contest the removal.",
            ),
            200,
        )
        assert dispute["hold"] and dispute["moderation_snapshot"] is None
        assert require(lead.get(group), 200)["hold"]
        assert (
            write(
                lead,
                f"{proposals}/{round_['id']}/decisions",
                "close-after-objection",
                semantic_version=round_["version"],
                expected_decision_version=0,
                action="accept",
            ).status_code
            == 409
        )


def test_moderation_for_responsibility_uses_current_accepted_reassignment(settings):
    from test_governance import action, offer

    app = create_app(settings)
    with browser(app) as lead, browser(app) as member:
        register(lead, "lead")
        register(member, "member")
        path, task_url, issue = work_issue(lead, member)
        memberships = {row["role"]: row["id"] for row in require(lead.get(path + "/members"), 200)}
        governance = path + "/governance"
        for version, client, recipient in ((3, member, "member"), (4, lead, "teamlead")):
            change = offer(
                lead,
                governance,
                f"change-{version}",
                "responsibility",
                {
                    "task_id": task_url.rsplit("/", 1)[-1],
                    "recipient_id": memberships[recipient],
                    "expected_version": version,
                    "reason": "Agreed change of responsibility",
                },
            )
            approved = action(client, governance, change, "responsibility", f"accept-{version}")
            assert approved["status"] == "accepted"
            if version == 3:
                obsolete = approved["proposal_id"]
        proposals = path + "/discussion-proposals"
        target = memberships["member"]
        require(
            write(
                lead,
                proposals,
                "start-new",
                problem_id=issue,
                invitee_ids=[target],
                intent="propose_and_join",
            ),
            202,
        )
        received = require(member.get(proposals), 200)[0]
        accepted = require(
            write(
                member,
                f"{proposals}/{received['id']}/decisions",
                "accept",
                semantic_version=1,
                expected_decision_version=0,
                action="accept",
            ),
            200,
        )
        group = path + "/discussions/" + accepted["discussion_id"]
        period = require(member.get(group), 200)["admission_id"]
        body = {
            "basis": "responsibility_change",
            "expected_period": period,
            "target_id": target,
            "reason": "The responsibility changed",
        }
        stale = write(
            lead, group + "/removals", "stale", **body, responsibility_decision_id=obsolete
        )
        assert stale.status_code == 409
        assert stale.json()["error"]["code"] == "responsibility_change_required"
        assert member.get(group).status_code == 200
        assert (
            write(
                lead,
                group + "/removals",
                "current",
                **body,
                responsibility_decision_id=approved["proposal_id"],
            ).status_code
            == 204
        )
        assert member.get(group).status_code == 404
        assert not require(lead.get(group), 200)["hold"]


def test_forced_removal_and_late_ballot_cannot_restore_history(settings):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    app = create_app(settings)
    with browser(app) as lead, browser(app) as peer, browser(app) as late:
        register(lead, "lead")
        register(peer, "peer")
        identity = register(late, "late").json()["id"]
        path, _, issue = work_issue(lead, peer)
        joined(lead, late, path)
        memberships = require(lead.get(path + "/members"), 200)
        late_id = next(item["id"] for item in memberships if item["user_id"] == identity)
        peer_id = next(
            item["id"] for item in memberships if item["role"] == "member" and item["id"] != late_id
        )
        proposals = path + "/discussion-proposals"
        require(
            write(
                lead,
                proposals,
                "seed",
                problem_id=issue,
                invitee_ids=[peer_id, late_id],
                intent="propose_and_join",
            ),
            202,
        )
        initial = require(peer.get(proposals), 200)[0]
        address = f"{proposals}/{initial['id']}/decisions"
        accepted = require(
            write(
                peer,
                address,
                "accept",
                action="accept",
                semantic_version=1,
                expected_decision_version=0,
            ),
            200,
        )
        group = path + "/discussions/" + accepted["discussion_id"]
        room = require(lead.get(group), 200)
        require(
            write(
                lead,
                group + "/invitations",
                "direct",
                member_id=late_id,
                expected_roster_version=room["version"],
            ),
            202,
        )
        invitation = next(row for row in require(late.get(proposals), 200) if row["kind"] == "join")
        require(
            write(
                late,
                f"{proposals}/{invitation['id']}/decisions",
                "join",
                action="accept",
                semantic_version=1,
                expected_decision_version=0,
            ),
            200,
        )
        late_period = require(late.get(group), 200)["admission_id"]
        for index in range(2):
            require(
                write(
                    lead,
                    group + "/messages",
                    f"note-{index}",
                    expected_period=room["admission_id"],
                    body=f"Prior private {index}",
                ),
                201,
            )
        old_cursor = require(late.get(group + "/messages", params={"limit": 1}), 200)["next_cursor"]
        assert old_cursor
        old_version = next(
            row["version"]
            for row in require(late.get(proposals), 200)
            if row["id"] == initial["id"]
        )

        barrier = Barrier(2)

        def remove():
            barrier.wait(timeout=5)
            return write(
                lead,
                group + "/removals",
                "race-remove",
                target_id=late_id,
                expected_period=late_period,
                basis="safety",
                reason="Safety incident",
            )

        def vote():
            barrier.wait(timeout=5)
            return write(
                late,
                address,
                "race-accept",
                action="accept",
                semantic_version=old_version,
                expected_decision_version=0,
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            outgoing = pool.submit(remove)
            pending = pool.submit(vote)
            assert outgoing.result(timeout=10).status_code == 204
            assert pending.result(timeout=10).status_code in {200, 404, 409}
        hidden = late.get(group + "/messages", params={"cursor": old_cursor})
        assert hidden.status_code == 404 and "Prior private" not in hidden.text
        assert require(late.get(path + "/discussions"), 200) == []
        assert require(late.get(proposals), 200) == []
        current = require(lead.get(group), 200)
        assert (
            write(
                lead,
                group + "/invitations",
                "regrant",
                member_id=late_id,
                expected_roster_version=current["version"],
            ).status_code
            == 409
        )


def test_human_problem_merge_retains_hold_and_requires_resolution_of_all_reports(settings):
    from test_execution import route
    from test_governance import activate_collective, offer, votes

    app = create_app(settings)
    with browser(app) as lead, browser(app) as member, browser(app) as peer:
        register(lead, "lead")
        register(member, "member")
        register(peer, "peer")
        path, _, (root, child) = materialize(lead, member=member)
        joined(lead, peer, path)
        root_url, child_url = route(path, root), route(path, child)
        primary = require(add(lead, root_url, 1, "Original report", key="root"), 200)
        duplicate = require(add(lead, child_url, 1, "Same affected integration", key="child"), 200)
        first = next(b["id"] for b in primary["execution"]["blockers"] if b["source"] == "manual")
        second = next(
            b["id"] for b in duplicate["execution"]["blockers"] if b["source"] == "manual"
        )
        team = {
            row["role"]: row["id"]
            for row in require(lead.get(path + "/members"), 200)
            if row["role"] == "teamlead"
        }
        target = next(
            row["id"]
            for row in require(member.get(path + "/members"), 200)
            if row["user_id"] == require(member.get("/api/v1/auth/me"), 200)["id"]
        )
        proposals = path + "/discussion-proposals"
        require(
            write(
                lead,
                proposals,
                "start",
                problem_id=first,
                invitee_ids=[target],
                intent="propose_and_join",
            ),
            202,
        )
        received = require(member.get(proposals), 200)[0]
        accepted = require(
            write(
                member,
                f"{proposals}/{received['id']}/decisions",
                "accept",
                semantic_version=1,
                expected_decision_version=0,
                action="accept",
            ),
            200,
        )
        group = path + "/discussions/" + accepted["discussion_id"]
        lead_view = require(lead.get(group), 200)
        require(
            write(
                lead,
                group + "/close-proposals",
                "close",
                expected_roster_version=lead_view["version"],
            ),
            201,
        )
        period = require(member.get(group), 200)["admission_id"]
        assert (
            write(
                lead,
                group + "/removals",
                "remove",
                basis="communication",
                expected_period=period,
                target_id=target,
                reason="Verified issue",
            ).status_code
            == 204
        )
        assert require(lead.get(group), 200)["hold"] is True

        governance = path + "/governance"
        parties = [lead, member, peer]
        assert activate_collective(parties, governance)["status"] == "accepted"
        info = {
            "retained_episode_id": second,
            "duplicate_episode_id": first,
            "reason": "Both reports reference the same shared integration",
        }
        request = offer(lead, governance, "unify", "merge_problem", info)
        assert request["status"] == "pending"
        assert (
            require(lead.get(root_url + f"/blockers/{first}/episode"), 200)["episode_id"] == first
        )
        complete = votes(parties, governance, request, ["yes"] * len(parties), "unify")
        assert complete["status"] == "accepted"
        assert offer(lead, governance, "unify", "merge_problem", info) == complete
        first_endpoint = root_url + f"/blockers/{first}"
        second_endpoint = child_url + f"/blockers/{second}"
        assert require(lead.get(first_endpoint + "/episode"), 200) == {
            "episode_id": second,
            "canonical_id": second,
            "previous_id": None,
            "resolved": False,
        }
        assert require(lead.get(group), 200)["hold"] is True
        assert peer.get(group).status_code == 404
        before = require(peer.get(proposals), 200)
        assert (
            require(
                write(
                    peer,
                    proposals,
                    "new",
                    problem_id=second,
                    invitee_ids=[team["teamlead"]],
                    intent="propose_and_join",
                ),
                202,
            )["status"]
            == "received"
        )
        assert require(peer.get(proposals), 200) == before

        after = require(resolve(lead, root_url, first, 2), 200)
        assert not require(lead.get(first_endpoint + "/episode"), 200)["resolved"]
        recur = {
            "observation": "The original error has returned",
            "relationship": "confirmed_recurrence",
            "expected_version": after["version"],
        }
        assert write(lead, first_endpoint + "/observations", "not-yet", **recur).status_code == 409
        require(
            write(
                lead,
                second_endpoint + "/resolve",
                "clear-child",
                expected_version=2,
                reason="Verified correction",
            ),
            200,
        )
        assert require(lead.get(second_endpoint + "/episode"), 200)["resolved"]
        working = require(write(lead, first_endpoint + "/observations", "recur", **recur), 200)
        new = next(b["id"] for b in working["execution"]["blockers"] if b["source"] == "manual")
        assert (
            require(lead.get(root_url + f"/blockers/{new}/episode"), 200)["previous_id"] == second
        )
        assert (
            require(
                write(
                    peer,
                    proposals,
                    "recur",
                    problem_id=new,
                    invitee_ids=[team["teamlead"]],
                    intent="propose_and_join",
                ),
                202,
            )["status"]
            == "received"
        )
        assert require(peer.get(proposals), 200) == before


def test_v35_problem_merge_migration_rolls_back_without_changes(settings, monkeypatch):
    from sqlite3 import OperationalError

    from backend.database import store

    with monkeypatch.context() as old:
        old.setattr(store, "SCHEMA_VERSION", 34)
        app = create_app(settings)
        with browser(app) as lead, browser(app) as member:
            register(lead, "lead")
            register(member, "member")
            path, _, episode = work_issue(lead, member)
    database = app.state.auth.database
    with monkeypatch.context() as broken:
        broken.setattr(store, "PROBLEM_MERGE_SCHEMA", (*store.PROBLEM_MERGE_SCHEMA, "INVALID DDL"))
        with pytest.raises(OperationalError):
            database.initialize()
    with database.transaction() as repo:
        conn = repo.connection
        assert conn.execute("PRAGMA user_version").fetchone() == (34,)
        assert not conn.execute(
            "SELECT 1 FROM sqlite_schema WHERE name='problem_merges'"
        ).fetchone()
        assert conn.execute("SELECT id FROM task_blockers").fetchall() == [(episode,)]
    database.initialize()
    database.initialize()
    with database.transaction() as repo:
        conn = repo.connection
        assert conn.execute("PRAGMA user_version").fetchone() == (45,)
        assert conn.execute(
            "SELECT project_id,id,canonical_id,episode_id FROM problem_identity"
        ).fetchall() == [
            (path.rsplit("/", 1)[-1], episode, episode, episode),
        ]
        assert conn.execute("PRAGMA quick_check").fetchone() == ("ok",)
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_correcting_a_resolution_reuses_the_episode_and_does_not_revive_a_stale_ballot(settings):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as member:
        register(lead, "lead")
        register(member, "member")
        path, task_url, issue = work_issue(lead, member)
        member_id = next(
            row["id"]
            for row in require(lead.get(path + "/members"), 200)
            if row["role"] == "member"
        )
        proposals = path + "/discussion-proposals"
        require(
            write(
                lead,
                proposals,
                "before",
                problem_id=issue,
                invitee_ids=[member_id],
                intent="propose_and_join",
            ),
            202,
        )
        pending = require(member.get(proposals), 200)[0]
        cleared = require(resolve(lead, task_url, issue, 3), 200)
        endpoint = task_url + f"/blockers/{issue}"
        assert require(lead.get(endpoint + "/episode"), 200)["resolved"]
        args = {
            "expected_version": cleared["version"],
            "observation": "The verification was invalid",
            "relationship": "corrected_resolution",
        }
        assert (
            write(member, endpoint + "/observations", "not-authorized", **args).status_code == 403
        )
        opened = require(write(lead, endpoint + "/observations", "correct", **args), 200)
        assert [row["id"] for row in opened["execution"]["blockers"]] == [issue]
        assert require(lead.get(endpoint + "/episode"), 200) == {
            "episode_id": issue,
            "canonical_id": issue,
            "previous_id": None,
            "resolved": False,
        }
        assert require(member.get(proposals), 200)[0]["state"] == "stale"
        assert (
            write(
                member,
                f"{proposals}/{pending['id']}/decisions",
                "old-ballot",
                semantic_version=1,
                expected_decision_version=0,
                action="accept",
            ).status_code
            == 409
        )
        assert require(member.get(path + "/discussions"), 200) == []
