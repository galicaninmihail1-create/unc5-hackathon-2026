"""Each statement is a distinct, version-checked human decision. No implied success."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from uuid import uuid4

from test_account_lifecycle import DELETE, DELETE_BODY
from test_auth import browser, register
from test_execution import decision, materialize, route
from test_governance import activate_collective, command, offer, votes
from test_package_handoffs import confirm, synthetic
from test_planning import create_app
from test_shared_feedback import final
from test_verification import require
from test_work_support import team


def post(person, path, key, kind, payload):
    g = path + "/governance"
    return command(
        person,
        g + "/proposals",
        key,
        decision_kind=kind,
        payload=payload,
        expected_version=require(person.get(g), 200)["version"],
    )


def test_claim_delivery_presentation_and_result_are_not_mutual_proofs(settings):
    app = create_app(settings)
    with browser(app) as lead:
        register(lead, "lead")
        path, _, (root, _) = materialize(lead)
        base = path + "/defense"
        done = base + "/epilogue"
        g = path + "/governance"
        state = require(lead.get(base), 200)
        assert not state["readiness_claim"] and not state["submission"]
        assert state["defense"] == "not_recorded" and not state["actual_result"]
        declaration = {
            "expected_basis": state["basis"],
            "claimed_readiness": "ready",
            "notes": "Personal assessment",
        }
        item = offer(lead, g, "ready", "declare_readiness", declaration)
        assert item["status"] == "accepted"
        assert offer(lead, g, "ready", "declare_readiness", declaration) == item
        claimed = require(lead.get(base), 200)
        assert (
            claimed["readiness_claim"]["current"]
            and claimed["readiness_claim"]["decision_id"] == item["proposal_id"]
        )
        assert claimed["confirmed_readiness"] == "unconfirmed" and claimed["submission"] is None
        assert claimed["basis"] != state["basis"]
        require(post(lead, path, "stale", "declare_readiness", declaration), 409)
        require(decision(lead, route(path, root), "start", 1), 200)
        now = require(lead.get(base), 200)
        assert not now["readiness_claim"]["current"]
        materials = {
            "product_version": "Local snapshot 1",
            "result_url": "https://demo.example/delivery",
            "presentation_url": "https://demo.example/slides",
            "demo_url": "https://demo.example/replay",
            "limitations": ["Open issue on the first step"],
            "artifact_revision_ids": [],
        }
        payload = {
            "expected_basis": now["basis"],
            "expected_plan_id": now["plan_id"],
            "expected_requirements_revision_id": now["requirements_revision_id"],
            "claimed_readiness": "partial",
            "notes": "Manual upload",
            "submitted_at": "2026-01-02T03:04:05Z",
            "materials": materials,
        }
        invalid = payload | {
            "materials": materials | {"result_url": "https://demo.example/?session=x"}
        }
        require(post(lead, path, "sensitive", "submit_project", invalid), 422)
        invalid = payload | {"materials": materials | {"artifact_revision_ids": [str(uuid4())]}}
        require(post(lead, path, "missing", "submit_project", invalid), 409)
        proposal = offer(lead, g, "submit", "submit_project", payload)
        assert proposal["status"] == "accepted"
        receipt = require(lead.get(base), 200)
        assert receipt["submission"]["status"] == "confirmed_by_user"
        assert receipt["submission"]["materials"] == materials
        assert receipt["submission"]["submitted_at"] == payload["submitted_at"]
        assert receipt["defense"] == "not_recorded" and receipt["actual_result"] is None
        assert receipt["confirmed_readiness"] == "unconfirmed"
        require(post(lead, path, "double", "submit_project", payload), 409)

        working = require(lead.get(done), 200)
        assert (
            working["state"] == "working" and "actual_result" in working["retrospective"]["unknown"]
        )
        event = offer(
            lead,
            g,
            "present",
            "record_defense",
            {
                "defense": "confirmed_by_user",
                "expected_basis": working["basis"],
                "notes": "Presented our demo.",
            },
        )
        presented = require(lead.get(done), 200)
        assert presented["defense"] == "confirmed_by_user" and not presented["actual_result"]
        assert presented["defense_source_id"] == event["proposal_id"]
        assert presented["state"] == "working" and presented["confirmed_readiness"] == "unconfirmed"
        assert presented["submission"] == receipt["submission"]
        assert final(lead, path)["status"] == "accepted"
        end = require(lead.get(done), 200)
        assert end["state"] == "completed" and end["actual_result"] is None
        assert "record_result" in require(lead.get(base), 200)["allowed_actions"]
        current = offer(
            lead,
            g,
            "actual",
            "record_result",
            {
                "expected_basis": end["basis"],
                "actual_result": "Participants report a partial delivery.",
            },
        )
        amended = require(lead.get(done), 200)
        assert amended["actual_result"]["source_id"] == current["proposal_id"]
        assert amended["actual_result"]["source"] == "human_statement"
        assert (
            amended["submission"] == receipt["submission"]
            and amended["outcome_id"] == end["outcome_id"]
        )
        assert amended["basis"] != end["basis"]
        assert "actual_result" not in amended["retrospective"]["unknown"]
        assert require(lead.get(base), 200)["actual_result"] == amended["actual_result"]
        assert (
            lead.get(
                done + "/download", params={"expected_basis": end["basis"], "format": "json"}
            ).status_code
            == 409
        )
        with app.state.auth.database.transaction() as repo:
            assert repo.connection.execute(
                "SELECT json_extract(snapshot,'$.actual_result') FROM project_outcomes"
            ).fetchone() == (None,)


def test_partial_completion_without_submission_can_record_only_a_later_human_defense(settings):
    with ExitStack() as stack:
        app, path, tasks, (lead, member, visitor) = team(stack, settings)
        url = path + "/defense/epilogue"
        assert final(lead, path)["status"] == "accepted"
        completed = require(member.get(url), 200)
        data = {
            "defense": "confirmed_by_user",
            "notes": "We presented",
            "expected_basis": completed["basis"],
        }
        assert post(member, path, "forbidden", "record_defense", data).status_code == 403
        assert visitor.get(url).status_code == 404
        with ThreadPoolExecutor(max_workers=2) as pool:
            codes = list(
                pool.map(
                    lambda i: (
                        post(lead, path, "defense-" + str(i), "record_defense", data).status_code
                    ),
                    [1, 2],
                )
            )
        assert sorted(codes) == [201, 409]
        actual = require(member.get(url), 200)
        assert (
            actual["basis"] != completed["basis"]
            and actual["outcome_id"] == completed["outcome_id"]
        )
        assert actual["defense"] == "confirmed_by_user"
        assert (
            not actual["actual_result"]
            and not actual["submission"]
            and not actual["readiness_claim"]
        )
        assert actual["tasks"] == completed["tasks"]
        assert set(actual["retrospective"]["unknown"]) >= {
            "contributions",
            "mentor_recommendations",
            "received_feedback",
            "actual_result",
        }


def test_readiness_vote_is_invalidated_by_a_work_change(settings):
    with ExitStack() as stack:
        _, path, (root, _), (lead, member, _) = team(stack, settings)
        g = path + "/governance"
        assert activate_collective([lead, member], g)["status"] == "accepted"
        decision_data = {
            "expected_basis": require(lead.get(path + "/defense"), 200)["basis"],
            "claimed_readiness": "ready",
            "notes": "Claim only",
        }
        candidate = offer(member, g, "vote", "declare_readiness", decision_data)
        voted = votes([member], g, candidate, ["yes"], "first")
        assert voted["status"] == "pending"
        require(decision(lead, route(path, root), "start", 1), 200)
        stale = require(lead.get(g + "/proposals/" + voted["proposal_id"]), 200)
        assert stale["status"] == "stale" and not stale["allowed_actions"]
        assert not require(lead.get(path + "/defense"), 200)["readiness_claim"]


def test_departed_contributor_is_minimized_without_losing_team_results(settings):
    with ExitStack() as stack:
        _, path, root, _, lead, member, _ = synthetic(stack, settings)
        result = confirm(lead, member, path, root)
        assert final(lead, path)["status"] == "accepted"
        url = path + "/defense/epilogue"
        before = require(lead.get(url), 200)
        reviewer = next(
            x for x in before["retrospective"]["contributions"] if x["activity"] == "reviewed"
        )
        assert reviewer["membership_id"]
        assert member.request("DELETE", DELETE, json=DELETE_BODY).status_code == 204
        after = require(lead.get(url), 200)
        assert before["basis"] != after["basis"]
        assert not next(
            x for x in after["retrospective"]["contributions"] if x["activity"] == "reviewed"
        )["membership_id"]
        assert after["results"][0]["result_id"] == result
        assert (
            lead.get(
                url + "/download", params={"format": "json", "expected_basis": before["basis"]}
            ).status_code
            == 409
        )


def test_legacy_snapshot_only_uses_its_own_facts_and_markdown_keeps_input_inert(settings):
    app = create_app(settings)
    with browser(app) as lead:
        register(lead, "lead")
        path, _, (root, _) = materialize(lead)
        assert final(lead, path, notes="## No new section").get("status") == "accepted"
        url = path + "/defense/epilogue"
        with app.state.auth.database.transaction(write=True) as repo:
            repo.connection.execute(
                "UPDATE project_outcomes SET snapshot=json_remove(snapshot,'$.retrospective') "
                "WHERE project_id=?",
                (path.split("/")[-1],),
            )
        old = require(lead.get(url), 200)
        assert old["retrospective"]["historical_snapshot_only"]
        assert not old["retrospective"]["decisions"]
        assert "decisions" in old["retrospective"]["unknown"]
        assert root["id"] in old["retrospective"]["unfinished_task_ids"]
        md = lead.get(
            url + "/download", params={"format": "markdown", "expected_basis": old["basis"]}
        )
        assert md.status_code == 200 and "## Исходная концепция" in md.text
        assert "\n## No new section" not in md.text and "Итоговый результат неизвестен" in md.text
