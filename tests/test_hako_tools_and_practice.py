"""Private tool status, explicit practice choice and evidence-backed directions."""

from test_auth import browser, register
from test_execution import decision, materialize, route
from test_governance import command
from test_lobby import joined
from test_planning import create_app
from test_results import move, verdict
from test_verification import prepare, require


def test_private_tool_state_normalizes_alias_and_keeps_manual_work(settings):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as other:
        register(lead, "lead")
        register(other, "other")
        path, _, (task, _) = materialize(lead)
        joined(lead, other, path, "mentor")
        tools = path + "/skills/me/tools"
        before = require(lead.get(tools), 200)
        assert next(row for row in before if row["id"] == "claude-code")["basis"] == "unknown"
        body = {"expected_version": 0, "availability": "unavailable", "access": "paid"}
        selected = require(lead.put(tools + "/Claude%20Code", json=body), 200)
        assert selected["id"] == "claude-code"
        assert selected["basis"] == "declared"
        assert require(lead.put(tools + "/claude-code", json=body), 200) == selected
        assert require(other.get(tools), 200) == before
        packages = path + "/work-packages"
        denied = lead.post(packages, json={"task_id": task["id"], "tool": "Claude Code"})
        assert denied.status_code == 409
        assert (
            require(lead.post(packages, json={"task_id": task["id"]}), 200)["manifest"]["target"]
            == "manual"
        )


def test_practice_acceptance_and_refusal_leave_work_unchanged(settings):
    app = create_app(settings)
    with browser(app) as lead:
        register(lead, "lead")
        path, approved, (task, _) = materialize(lead)
        endpoint = path + "/mini-dialogues"
        args = {"task_id": task["id"], "expected_source_version": approved["version"]}
        assert (
            command(
                lead, endpoint + "/practice", "false", **args, explicit_consent=False
            ).status_code
            == 422
        )
        assert require(lead.get(endpoint), 200) == []
        practice = require(
            command(lead, endpoint + "/practice", "consent", **args, explicit_consent=True), 201
        )
        assert practice["scenario"] == "optional_practice"
        rejected = require(
            command(
                lead,
                endpoint + "/" + practice["question_id"] + "/actions",
                "refuse",
                action="refuse",
                expected_state_version=practice["version"],
            ),
            200,
        )
        assert rejected["state"] == "refused"
        url = route(path, task)
        assert require(lead.get(url), 200)["status"] == "todo"
        require(decision(lead, url, "start", 1), 200)
        request = command(
            lead,
            endpoint + "/practice",
            "working",
            task_id=task["id"],
            expected_source_version=approved["version"],
            explicit_consent=True,
        )
        assert request.status_code == 409
        assert request.json()["error"]["code"] == "practice_deferred_for_work"


def test_work_evidence_requires_a_current_independent_check(settings):
    from test_results import reviewer_plan

    app = create_app(settings)
    with browser(app) as lead, browser(app) as teammate:
        register(lead, "lead")
        reviewer = register(teammate, "reviewer").json()["id"]
        path, _, (task, _) = materialize(
            lead, member=teammate, change=reviewer_plan(lead, reviewer)
        )
        endpoint = path + "/skills/me/evidence"
        assert require(lead.get(endpoint), 200) == []
        url, result, criterion, material = prepare(lead, path, task)
        assert require(lead.get(endpoint), 200) == []
        require(verdict(teammate, result, 5, criterion, evidence=[material]), 201)
        require(move(teammate, url, "complete", 6, result), 200)
        references = require(lead.get(endpoint), 200)
        assert references[0]["basis"] == "confirmed_work"
        assert references[0]["result_id"] == result.rsplit("/", 1)[-1]
        assert require(teammate.get(endpoint), 200) == []


def test_critical_blocker_opens_a_private_follow_up_without_changing_work(settings):
    from test_execution import add, resolve
    from test_verification import critical_plan

    app = create_app(settings)
    with browser(app) as lead, browser(app) as reviewer:
        register(lead, "lead")
        person = register(reviewer, "reviewer").json()["id"]
        path, _, (task, _) = materialize(
            lead,
            member=reviewer,
            change=critical_plan(lead, person),
        )
        url = route(path, task)
        require(decision(lead, url, "start", 1), 200)
        card = require(add(lead, url, 2, "A required check is blocked"), 200)
        assert card["status"] == "blocked"
        endpoint = path + "/mini-dialogues"
        questions = require(lead.get(endpoint), 200)
        assert [row["scenario"] for row in questions] == ["critical_blocker"]
        assert require(reviewer.get(endpoint), 200) == []
        require(resolve(lead, url, card["execution"]["blockers"][0]["id"], 3), 200)
        assert require(lead.get(endpoint), 200)[0]["state"] == "stale"


def test_follow_ups_track_individual_open_blockers_and_deduplicate_replays(settings):
    from test_execution import add, resolve
    from test_verification import critical_plan

    app = create_app(settings)
    with browser(app) as lead, browser(app) as reviewer:
        register(lead, "lead")
        person = register(reviewer, "reviewer").json()["id"]
        path, _, (task, _) = materialize(lead, member=reviewer, change=critical_plan(lead, person))
        url, mini = route(path, task), path + "/mini-dialogues"
        require(decision(lead, url, "start", 1), 200)
        card = require(add(lead, url, 2, "First distinct obstacle"), 200)
        first = require(lead.get(mini), 200)[0]
        blocker = card["execution"]["blockers"][0]["id"]
        require(add(lead, url, 2, "First distinct obstacle"), 200)
        assert require(lead.get(mini), 200) == [first]
        require(add(lead, url, 3, "Second distinct obstacle"), 200)
        second, previous = require(lead.get(mini), 200)
        assert previous == first and second["question_id"] != first["question_id"]
        require(resolve(lead, url, blocker, 4), 200)
        unresolved, resolved = require(lead.get(mini), 200)
        assert unresolved["question_id"] == second["question_id"]
        assert (unresolved["state"], resolved["state"]) == ("pending", "stale")
        assert "source_blocker_id" not in unresolved and "source_blocker_id" not in resolved
        assert require(reviewer.get(mini), 200) == []
