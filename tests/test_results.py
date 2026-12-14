"""Result contracts through real API handlers with independent sessions."""

from dataclasses import replace
from uuid import uuid4

import pytest
from conftest import drop_sync_schema
from test_auth import COOKIE, browser, register
from test_execution import materialize, route
from test_planning import create_app, task

from backend.services import task_results


def write(client, endpoint, key, **body):
    return client.post(endpoint, json=body, headers={"Idempotency-Key": key})


def revision(client, path, task_url, version, criterion, key="report"):
    response = write(
        client,
        task_url + "/results",
        key,
        expected_version=version,
        summary="Completed the work and recorded the test",
        claimed_criterion_ids=[criterion],
    )
    response.raise_for_status()
    return f"{path}/results/{response.json()['id']}", response.json()["task_version"]


def move(client, task_url, action, version, result_url=None, **extra):
    if result_url:
        extra = {
            "result_id": result_url.split("/")[-1],
            "result_version": 1,
            **extra,
        }
    return write(
        client,
        task_url + "/transitions",
        f"{action}-{task_url.split('/')[-1]}-{version}",
        expected_version=version,
        action=action,
        **extra,
    )


def log(client, url, version, criterion, *, source="participant"):
    return write(
        client,
        url + "/evidence",
        f"evidence-{version}-{url.split('/')[-1]}",
        expected_version=version,
        criterion_id=criterion,
        kind="check_log",
        source=source,
        text="Observed expected output on a local run",
    )


def verdict(
    client,
    url,
    version,
    criterion,
    *,
    result="confirmed",
    evidence=(),
    verification_kind="human_inspection",
):
    return write(
        client,
        url + "/reviews",
        f"decision-{version}-{url.split('/')[-1]}",
        expected_version=version,
        criterion_id=criterion,
        decision=result,
        verification_kind=verification_kind,
        method="Manual test",
        reason="Manually reproduced the acceptance scenario",
        evidence_ids=list(evidence),
        limitations=["Local environment"],
    )


def reviewer_plan(client, reviewer):
    def edit(path, _, __, plan):
        members = client.get(path + "/members").json()
        reviewer_id = next(item["id"] for item in members if item["user_id"] == reviewer)
        plan["tasks"][0].update(confirmation_policy="reviewer", reviewer_membership_id=reviewer_id)

    return edit


def test_independent_review_return_revision_complete_reopen_and_restart(settings):
    settings = replace(settings, ai_disabled=True)
    with browser(create_app(settings)) as lead, browser(create_app(settings)) as reviewer:
        # Both sessions share SQLite. The fixtures can also be used against Uvicorn.
        ids = register(lead, "lead").json(), register(reviewer, "reviewer").json()

        def configure(path, req, owner, plan):
            reviewer_plan(lead, ids[1]["id"])(path, req, owner, plan)
            plan["tasks"][1]["confirmation_policy"] = "self"
            plan["tasks"].append(task("C", owner, req, 50, 60))

        path, approved, (root, child, independent) = materialize(
            lead, member=reviewer, change=configure
        )
        task_url = route(path, root)
        criterion = root["criteria"][0]["id"]
        move(lead, task_url, "start", 1).raise_for_status()
        first, version = revision(lead, path, task_url, 2, criterion)
        assert version == 3
        assert move(lead, task_url, "submit_for_review", 3, first).status_code == 409
        write(
            lead,
            first + "/evidence",
            "unverified-url",
            expected_version=3,
            criterion_id=criterion,
            kind="repository",
            url="https://example.test/work",
        ).raise_for_status()
        assert move(lead, task_url, "submit_for_review", 4, first).status_code == 409
        log(lead, first, 4, criterion, source="external_ai").raise_for_status()
        assert move(lead, task_url, "submit_for_review", 5, first).status_code == 409
        old_material = log(lead, first, 5, criterion).json()["id"]
        move(lead, task_url, "submit_for_review", 6, first).raise_for_status()
        assert verdict(lead, first, 7, criterion).status_code == 403
        denial = verdict(reviewer, first, 7, criterion, result="changes_required")
        denial.raise_for_status()
        move(
            reviewer, task_url, "request_changes", 8, first, review_id=denial.json()["id"]
        ).raise_for_status()
        second, _ = revision(lead, path, task_url, 9, criterion, key="second")
        material = log(lead, second, 10, criterion).json()["id"]
        move(lead, task_url, "submit_for_review", 11, second, result_version=2).raise_for_status()
        assert move(reviewer, task_url, "complete", 12, second, result_version=2).status_code == 409
        assert verdict(reviewer, second, 12, criterion, evidence=[str(uuid4())]).status_code == 422
        assert verdict(reviewer, second, 12, criterion, evidence=[old_material]).status_code == 422
        verdict(
            reviewer,
            second,
            12,
            criterion,
            evidence=[material],
            verification_kind="documented_check",
        ).raise_for_status()
        assert lead.get(second + "/evidence").json()[0]["state"] == "documented_check"
        verdict(reviewer, second, 13, criterion, result="suggestion").raise_for_status()
        done = move(reviewer, task_url, "complete", 14, second, result_version=2)
        assert done.status_code == 200, done.text
        assert done.json()["result"]["confirmation_current"]
        child_url = route(path, child)
        child_criterion = child["criteria"][0]["id"]
        assert lead.get(child_url).json()["actions"]["start"]["allowed"]
        move(lead, child_url, "start", 1).raise_for_status()
        child_result, _ = revision(lead, path, child_url, 2, child_criterion, key="child")
        assert (
            move(lead, child_url, "submit_for_review", 3, second, result_version=2).status_code
            == 404
        )
        move(lead, child_url, "submit_for_review", 3, child_result).raise_for_status()
        verdict(lead, child_result, 4, child_criterion).raise_for_status()
        move(
            lead, task_url, "reopen", 15, second, reason="Check a regression", result_version=2
        ).raise_for_status()
        dependent = lead.get(route(path, child)).json()
        assert dependent["version"] == 5
        assert dependent["execution"]["dependency_review_required"]
        assert dependent["result"]["needs_review"]
        assert move(lead, child_url, "complete", 5, child_result).json()["error"]["code"] == (
            "result_context_stale"
        )
        move(lead, route(path, independent), "start", 1).raise_for_status()
        assert lead.get(first).json()["state"] == "closed"
        assert lead.get(path + "/plan").json()["approved"] == approved
        assert len(lead.get(task_url + "/results").json()) == 2
        cookie = lead.cookies[COOKIE]
    with browser(create_app(settings), cookies={COOKIE: cookie}) as lead:
        history = lead.get(second).json()
        assert history["historically_confirmed"] and not history["confirmation_current"]
        assert not lead.get(second + "/reviews").json()[-1]["current"]


def test_self_confirmation_version_and_idempotency(settings):
    with browser(create_app(settings)) as lead:
        register(lead, "lead")

        def edit(_, __, ___, plan):
            plan["tasks"][0]["confirmation_policy"] = "self"

        path, _, (root, child) = materialize(lead, change=edit)
        url = route(path, root)
        move(lead, url, "start", 1).raise_for_status()
        criterion = root["criteria"][0]["id"]
        for invalid in [child["criteria"][0]["id"], str(uuid4())]:
            assert (
                write(
                    lead,
                    url + "/results",
                    "invalid",
                    expected_version=2,
                    summary="Report",
                    claimed_criterion_ids=[invalid],
                ).status_code
                == 422
            )
        result, version = revision(lead, path, url, 2, criterion)
        assert revision(lead, path, url, 2, criterion) == (result, version)
        assert (
            move(lead, url, "submit_for_review", 3, result, result_version=2).json()["error"][
                "code"
            ]
            == "result_version_conflict"
        )
        move(lead, url, "submit_for_review", 3, result).raise_for_status()
        assert move(lead, url, "complete", 4, result).status_code == 409
        verdict(lead, result, 4, criterion).raise_for_status()
        assert move(lead, url, "complete", 5, result).json()["status"] == "done"


def test_attachment_format_quota_download_and_project_scope(settings, monkeypatch):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as stranger:
        register(lead, "lead")
        register(stranger, "stranger")
        path, _, (root, _) = materialize(lead)
        url = route(path, root)
        move(lead, url, "start", 1).raise_for_status()
        criterion = root["criteria"][0]["id"]
        result, _ = revision(lead, path, url, 2, criterion)
        attachment = result + "/attachments"

        def upload(name, data, key, version=3):
            return lead.post(
                attachment,
                params={"filename": name, "criterion_id": criterion, "expected_version": version},
                content=data,
                headers={"Idempotency-Key": key},
            )

        assert upload("x.svg", b"<svg></svg>", "svg").status_code == 415
        assert upload("x.png", b"plain text", "png").status_code == 415
        assert upload("x.log", b"x" * (task_results.FILE_LIMIT + 1), "large").status_code == 413
        oversized = lead.post(
            attachment,
            params={"filename": "chunked.log", "criterion_id": criterion, "expected_version": 3},
            content=iter([b"x" * task_results.FILE_LIMIT, b"y"]),
            headers={"Idempotency-Key": "stream"},
        )
        assert oversized.status_code == 413
        response = upload("../audit.log", b"PASS\n", "log")
        assert response.status_code == 201, response.text
        assert upload("../audit.log", b"PASS\n", "log").json() == response.json()
        file_url = attachment + "/" + response.json()["id"]
        fetched = lead.get(file_url)
        assert fetched.content == b"PASS\n"
        assert fetched.headers["content-disposition"] == 'attachment; filename="audit.log"'
        assert fetched.headers["x-content-type-options"] == "nosniff"
        assert stranger.get(file_url).status_code == 404
        other = stranger.post("/api/v1/projects", json={"name": "Other"}).json()["id"]
        assert stranger.get(file_url.replace(path.split("/")[-1], other)).status_code == 404
        monkeypatch.setattr(task_results, "PROJECT_FILE_LIMIT", 7)
        assert upload("other.log", b"PASS\n", "quota", version=4).status_code == 413
        records = lead.get(result + "/evidence").json()
        assert len(records) == 1 and records[0]["state"] == "viewable"


@pytest.mark.parametrize("policy", ["reviewer", "milestone"])
def test_missing_future_confirmation_keeps_task_in_review(settings, policy):
    with browser(create_app(settings)) as lead, browser(create_app(settings)) as reviewer:
        register(lead, "lead")
        user = register(reviewer, "reviewer").json()

        def edit(path, req, owner, plan):
            root = plan["tasks"][0]
            if policy == "reviewer":
                reviewer_plan(lead, user["id"])(path, req, owner, plan)
                root["priority"] = "critical"
            else:
                root.update(confirmation_policy="milestone", milestone_id="demo")

        path, _, (root, _) = materialize(
            lead, member=reviewer if policy == "reviewer" else None, change=edit
        )
        url = route(path, root)
        criterion = root["criteria"][0]["id"]
        move(lead, url, "start", 1).raise_for_status()
        result, _ = revision(lead, path, url, 2, criterion)
        log(lead, result, 3, criterion).raise_for_status()
        move(lead, url, "submit_for_review", 4, result).raise_for_status()
        actor = reviewer if policy == "reviewer" else lead
        if policy == "milestone":
            assert move(actor, url, "complete", 5, result).json()["error"]["code"] == (
                "milestone_review_required"
            )
        else:
            assert move(actor, url, "complete", 5, result).json()["error"]["code"] == (
                "critical_review_required"
            )
        assert actor.get(url).json()["status"] == "review"


def test_reviewer_revocation_and_expiry(settings, monkeypatch):
    from backend.database.store import Database
    from backend.services import planning

    with browser(create_app(settings)) as lead, browser(create_app(settings)) as reviewer:
        register(lead, "lead")
        user = register(reviewer, "reviewer").json()
        path, _, (root, _) = materialize(
            lead, member=reviewer, change=reviewer_plan(lead, user["id"])
        )
        url = route(path, root)
        criterion = root["criteria"][0]["id"]
        move(lead, url, "start", 1).raise_for_status()
        result, _ = revision(lead, path, url, 2, criterion)
        material = log(lead, result, 3, criterion).json()["id"]
        move(lead, url, "submit_for_review", 4, result).raise_for_status()
        original = planning.PlanningService.change_task

        def revoke(service, *args, **kwargs):
            with Database(settings.database_path).transaction(write=True) as repo:
                repo.connection.execute(
                    "UPDATE project_memberships SET state='removed' WHERE id=?",
                    (root["reviewer_membership_id"],),
                )
            return original(service, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(planning.PlanningService, "change_task", revoke)
            assert verdict(reviewer, result, 5, criterion, evidence=[material]).status_code == 404
        assert lead.get(result + "/reviews").json() == []
        assert reviewer.get(result).status_code == 404
        with Database(settings.database_path).transaction(write=True) as repo:
            repo.connection.execute("UPDATE sessions SET expires_at=1")
        assert lead.get(result).status_code == 401


def test_v10_rollback_and_repeated_initialization(settings, monkeypatch):
    import sqlite3

    from test_execution import add, decision

    from backend.database import store
    from backend.database.store import Database

    with browser(create_app(settings)) as lead:
        register(lead, "lead")
        path, _, (root, _) = materialize(lead)
        url = route(path, root)
        decision(lead, url, "start", 1).raise_for_status()
        add(lead, url, 2, "Existing manual blocker").raise_for_status()
    db = Database(settings.database_path)
    with db.transaction(write=True) as repo:
        drop_sync_schema(repo.connection)
        for table in ("task_criterion_reviews", "task_result_evidence", "task_result_revisions"):
            repo.connection.execute(f"DROP TABLE {table}")
        repo.connection.execute("PRAGMA user_version=10")
        tables = [
            name
            for (name,) in repo.connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        ]
        before = {
            table: repo.connection.execute(f'SELECT * FROM "{table}" ORDER BY rowid').fetchall()
            for table in tables
        }
        original = [row[1] for row in repo.connection.execute("PRAGMA table_info(ai_jobs)")]
        job_keys = repo.connection.execute("SELECT rowid,id FROM ai_jobs ORDER BY rowid").fetchall()
        assert job_keys and "external_seal" not in original

    def check_legacy_data(conn, *, upgraded):
        columns = list(conn.execute("PRAGMA table_info(ai_jobs)"))
        expected = [*original, "external_seal"] if upgraded else original
        assert [row[1] for row in columns] == expected
        assert conn.execute("SELECT rowid,id FROM ai_jobs ORDER BY rowid").fetchall() == job_keys
        if upgraded:
            assert columns[-1][2:] == ("TEXT", 0, None, 0)
            assert conn.execute(
                "SELECT rowid,id,external_seal FROM ai_jobs ORDER BY rowid"
            ).fetchall() == [(*key, None) for key in job_keys]
            assert conn.execute("SELECT * FROM external_processing_receipts").fetchall() == []
        # Compare every original value without changing the saved v10 snapshot.
        fields = ",".join(f'"{name}"' for name in original)
        assert before == {
            table: conn.execute(
                f'SELECT {fields if table == "ai_jobs" else "*"} FROM "{table}" ORDER BY rowid'
            ).fetchall()
            for table in tables
        }

    with monkeypatch.context() as patch:
        patch.setattr(store, "RESULT_SCHEMA", (*store.RESULT_SCHEMA, "INVALID DDL"))
        with pytest.raises(sqlite3.OperationalError):
            db.initialize()
    with db.transaction() as repo:
        assert repo.connection.execute("PRAGMA user_version").fetchone() == (10,)
        assert not repo.connection.execute(
            "SELECT name FROM sqlite_master WHERE name='task_result_revisions'"
        ).fetchone()
        check_legacy_data(repo.connection, upgraded=False)
    for _ in range(2):
        db.initialize()
        with db.transaction() as repo:
            assert repo.connection.execute("PRAGMA user_version").fetchone() == (44,)
            assert repo.connection.execute("PRAGMA foreign_key_check").fetchall() == []
            assert repo.connection.execute("PRAGMA quick_check").fetchall() == [("ok",)]
            check_legacy_data(repo.connection, upgraded=True)
            assert not repo.connection.execute("SELECT id FROM task_result_revisions").fetchall()


def test_review_write_rollback_concurrency_and_retry(settings):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from backend.database.store import Database

    app = create_app(settings)
    with browser(app) as lead:
        register(lead, "lead")

        def edit(_, __, ___, plan):
            plan["tasks"][0]["confirmation_policy"] = "self"

        path, _, (root, _) = materialize(lead, change=edit)
        url = route(path, root)
        criterion = root["criteria"][0]["id"]
        move(lead, url, "start", 1).raise_for_status()
        result, _ = revision(lead, path, url, 2, criterion)
        move(lead, url, "submit_for_review", 3, result).raise_for_status()
        with Database(settings.database_path).transaction(write=True) as repo:
            repo.connection.execute(
                """CREATE TRIGGER reject_review BEFORE INSERT ON membership_events
                   WHEN NEW.kind='plan_task_criterion_reviewed'
                   BEGIN SELECT RAISE(ABORT, 'simulated failure'); END"""
            )
        cookie = lead.cookies[COOKIE]
        with browser(app, cookies={COOKIE: cookie}, raise_server_exceptions=False) as failing:
            assert verdict(failing, result, 4, criterion).status_code == 409
        assert lead.get(result + "/reviews").json() == []
        assert lead.get(url).json()["version"] == 4
        with Database(settings.database_path).transaction(write=True) as repo:
            repo.connection.execute("DROP TRIGGER reject_review")
        barrier = Barrier(2)

        def compete(key):
            with browser(app, cookies={COOKIE: cookie}) as actor:
                barrier.wait(timeout=10)
                return write(
                    actor,
                    result + "/reviews",
                    key,
                    expected_version=4,
                    criterion_id=criterion,
                    decision="confirmed",
                    method="Manual check",
                    reason="Observed the outcome",
                )

        with ThreadPoolExecutor(2) as pool:
            responses = list(pool.map(compete, ["left", "right"]))
        assert sorted(response.status_code for response in responses) == [201, 409]
        winner = next(response for response in responses if response.status_code == 201)
        key = "left" if responses[0] is winner else "right"
        repeated = write(
            lead,
            result + "/reviews",
            key,
            expected_version=4,
            criterion_id=criterion,
            decision="confirmed",
            method="Manual check",
            reason="Observed the outcome",
        )
        assert repeated.json() == winner.json()
        assert len(lead.get(result + "/reviews").json()) == 1


def test_mentor_scope_and_historical_contributor_exclusion(settings):
    with (
        browser(create_app(settings)) as lead,
        browser(create_app(settings)) as mentor,
    ):
        register(lead, "lead")
        user = register(mentor, "mentor").json()
        path, _, (root, child) = materialize(
            lead, mentor=mentor, change=reviewer_plan(lead, user["id"])
        )
        url = route(path, root)
        criterion = root["criteria"][0]["id"]
        move(lead, url, "start", 1).raise_for_status()
        result, _ = revision(lead, path, url, 2, criterion)
        material = log(lead, result, 3, criterion).json()["id"]
        move(lead, url, "submit_for_review", 4, result).raise_for_status()
        assert mentor.get(route(path, child) + "/results").status_code == 404
        assert mentor.get(result).status_code == 200
        assert verdict(mentor, result, 5, criterion, evidence=[material]).status_code == 201
        assert move(lead, url, "complete", 6, result).status_code == 403
        assert move(mentor, url, "complete", 6, result).json()["status"] == "done"

    contributor = str(uuid4())
    author = str(uuid4())
    task_data = {
        "assignee_membership_id": str(uuid4()),
        "additional_assignee_membership_ids": [],
        "ended_additional_assignee_membership_ids": [contributor],
        "reviewer_membership_id": contributor,
    }
    assert not task_results.independent_reviewer(
        task_data,
        contributor,
        {"author_membership_id": author},
    )
    task_data["reviewer_membership_id"] = author
    assert not task_results.independent_reviewer(
        task_data,
        author,
        {"author_membership_id": author},
    )


def test_reopen_preserves_completed_descendant_without_unblocking_its_child(settings):
    with browser(create_app(settings)) as lead:
        register(lead, "lead")

        def edit(_, req, owner, plan):
            plan["tasks"].append(task("C", owner, req, 50, 60, depends_on=["B"]))
            for card in plan["tasks"]:
                card["confirmation_policy"] = "self"

        path, _, (root, child, grandchild) = materialize(lead, change=edit)
        reports = []
        for card in (root, child):
            url = route(path, card)
            criterion = card["criteria"][0]["id"]
            move(lead, url, "start", 1).raise_for_status()
            report, _ = revision(lead, path, url, 2, criterion, key=card["id"])
            move(lead, url, "submit_for_review", 3, report).raise_for_status()
            verdict(lead, report, 4, criterion).raise_for_status()
            move(lead, url, "complete", 5, report).raise_for_status()
            reports.append(report)
        assert lead.get(route(path, grandchild)).json()["actions"]["start"]["allowed"]
        move(lead, route(path, root), "reopen", 6, reports[0], reason="Retest").raise_for_status()
        card = lead.get(route(path, child)).json()
        assert card["status"] == "done" and card["version"] == 6
        assert card["execution"]["dependency_review_required"]
        assert (
            card["result"]["historically_confirmed"] and not card["result"]["confirmation_current"]
        )
        assert not lead.get(reports[1] + "/reviews").json()[0]["current"]
        blocked = move(lead, route(path, grandchild), "start", 1)
        assert blocked.json()["error"]["code"] == "unmet_dependencies"
