import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest
from conftest import authenticated_client, drop_sync_schema

from backend.database.store import Database
from backend.main import create_app


def plan(task_id):
    return {
        "name": "Неделя",
        "goal": "Показать результат",
        "start_date": "2026-12-01",
        "end_date": "2026-12-07",
        "task_ids": [task_id],
    }


def test_reopened_work_returns_to_backlog_and_preserves_history(client, project):
    root = f"/api/v1/projects/{project['id']}"
    task = client.post(root + "/tasks", json={"title": "Демонстрация"}).json()
    task_url = root + "/tasks/" + task["id"]
    first = client.post(root + "/sprints", json=plan(task["id"])).json()
    status_url = root + f"/sprints/{first['id']}/status"
    assert client.patch(status_url, json={"status": "active"}).status_code == 200
    assert client.patch(task_url, json={"status": "done"}).json()["sprint_id"] == first["id"]
    closed = client.patch(status_url, json={"status": "completed"}).json()
    assert closed["result"]["completion_percent"] == 100

    reopened = client.patch(task_url, json={"status": "in_progress"}).json()
    assert reopened["sprint_id"] is None
    assert client.get(root + "/progress").json()["completion_percent"] == 0
    assert client.delete(task_url).status_code == 409
    assert client.post(root + "/sprints", json=plan(task["id"])).status_code == 201
    assert client.get(root + "/sprints").json()[0] == closed


def test_concurrent_start_and_progress_agree_with_coach_snapshot(client, project):
    root = f"/api/v1/projects/{project['id']}"
    starts = []
    for name in ("А", "Б"):
        task = client.post(root + "/tasks", json={"title": name}).json()
        sprint = client.post(root + "/sprints", json=plan(task["id"])).json()
        starts.append(root + f"/sprints/{sprint['id']}/status")
        for date, member, blockers in [
            ("2026-12-03", "Айдар", [name]),
            ("2026-12-02", "Айдар", ["Уже решено"]),
            ("2026-12-03", "Денис", []),
        ]:
            response = client.post(
                root + "/ceremonies/daily",
                json={
                    "sprint_id": sprint["id"],
                    "occurred_on": date,
                    "data": {"member": member, "blockers": blockers},
                },
            )
            assert response.status_code == 201

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda url: client.patch(url, json={"status": "active"}), starts))
    assert sorted(response.status_code for response in responses) == [200, 409]
    started_index = next(i for i, response in enumerate(responses) if response.status_code == 200)
    progress = client.get(root + "/progress").json()
    assert progress["current_sprint"]["total"] == 1
    assert progress["total"] == 2
    assert progress["blockers"] == [["А"], ["Б"]][started_index]
    assert client.app.state.projects.context(project["id"])["progress"] == progress


def test_failed_schema_creation_rolls_back_without_touching_existing_data(tmp_path):
    path = tmp_path / "existing.sqlite3"
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("CREATE TABLE coach_replies (note TEXT)")
        connection.execute("INSERT INTO coach_replies VALUES ('existing data')")

    db = Database(str(path))
    with pytest.raises(sqlite3.OperationalError, match="project_id"):
        db.initialize()

    with closing(sqlite3.connect(path)) as connection, connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (0,)
        tables = connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        assert tables.fetchall() == [("coach_replies",)]
        assert connection.execute("SELECT note FROM coach_replies").fetchone() == ("existing data",)
        connection.execute("ALTER TABLE coach_replies RENAME TO old_notes")

    db.initialize()
    with db.transaction() as repo:
        assert repo.connection.execute("PRAGMA user_version").fetchone() == (29,)
        assert repo.project_page(0, 1, "unused") == []


def test_v1_reopened_tasks_migrate_on_restart_without_altering_sprint_results(
    client, project, settings
):
    root = f"/api/v1/projects/{project['id']}"
    reopened, done, active = [
        client.post(root + "/tasks", json={"title": name}).json()["id"]
        for name in ("Повторно открытая", "Выполненная", "В новом спринте")
    ]
    sprint = client.post(
        root + "/sprints", json=plan(reopened) | {"task_ids": [reopened, done]}
    ).json()
    status_url = root + f"/sprints/{sprint['id']}/status"
    assert client.patch(status_url, json={"status": "active"}).status_code == 200
    for task_id in (reopened, done):
        assert client.patch(root + f"/tasks/{task_id}", json={"status": "done"}).status_code == 200
    closed = client.patch(status_url, json={"status": "completed"}).json()
    ongoing = client.post(root + "/sprints", json=plan(active)).json()
    next_status_url = root + f"/sprints/{ongoing['id']}/status"
    assert client.patch(next_status_url, json={"status": "active"}).status_code == 200
    old_tasks = {t["id"]: t for t in client.get(root + "/tasks").json()}
    old_tasks[reopened].update(status="review", needs_assignment=True)
    with closing(sqlite3.connect(settings.database_path)) as connection, connection:
        drop_sync_schema(connection)
        # This is the on-disk shape left by the published v1 status update.
        connection.execute("DROP TABLE task_execution_requests")
        connection.execute("DROP TABLE task_blockers")
        connection.execute("DROP TABLE task_collaborators")
        connection.execute("DROP TABLE task_dependencies")
        connection.execute("DROP TABLE critical_review_requests")
        connection.execute("DROP TABLE critical_review_decisions")
        for table in ("task_criterion_reviews", "task_result_evidence", "task_result_revisions"):
            connection.execute(f"DROP TABLE {table}")
        connection.execute("DROP TABLE plan_tasks")
        connection.execute("DROP TABLE milestone_confirmations")
        connection.execute("DROP TABLE plan_milestones")
        connection.execute("DROP TABLE plan_approval_requests")
        connection.execute("DROP TABLE plan_versions")
        connection.execute("DROP TABLE ai_usage")
        connection.execute("DROP TABLE ai_proposals")
        connection.execute("DROP TABLE ai_job_requests")
        connection.execute("DROP TABLE ai_jobs")
        connection.execute("DROP TABLE launch_requests")
        connection.execute("DROP TABLE launch_versions")
        connection.execute("DROP TABLE requirement_confirmations")
        connection.execute("DROP TABLE requirement_revisions")
        connection.execute("DROP TABLE requirement_ids")
        connection.execute("DROP TABLE case_versions")
        connection.execute("DROP TABLE task_assignments")
        connection.execute("DROP TABLE skill_profiles")
        connection.execute("DROP TABLE avatar_profiles")
        connection.execute("DROP TABLE lobby_revisions")
        connection.execute("DROP INDEX idx_tasks_id_project")
        connection.execute("DROP INDEX idx_memberships_id_project")
        connection.execute("DROP TABLE invitation_redemptions")
        connection.execute("DROP TABLE invitations")
        connection.execute("DROP TABLE membership_events")
        connection.execute("ALTER TABLE project_memberships DROP COLUMN state")
        connection.execute("PRAGMA user_version = 1")
        connection.execute(
            "UPDATE tasks SET data = json_set(data, '$.status', 'review') WHERE id = ?", (reopened,)
        )

    for _ in range(2):
        with authenticated_client(create_app(settings)) as restarted:
            tasks = {t["id"]: t for t in restarted.get(root + "/tasks").json()}
            assert tasks == old_tasks | {reopened: old_tasks[reopened] | {"sprint_id": None}}
            assert restarted.get(root + "/sprints").json()[0] == closed
            with restarted.app.state.projects.database.transaction() as repo:
                assert repo.connection.execute("PRAGMA user_version").fetchone() == (29,)
                row = repo.connection.execute(
                    "SELECT sprint_id, json_type(data, '$.sprint_id') FROM tasks WHERE id = ?",
                    (reopened,),
                ).fetchone()
                assert row == (None, "null")


def test_migration_rejects_ambiguous_sprint_links_and_newer_databases(client, project, settings):
    root = f"/api/v1/projects/{project['id']}"
    task = client.post(root + "/tasks", json={"title": "Проверка"}).json()
    sprint = client.post(root + "/sprints", json=plan(task["id"])).json()
    db = Database(settings.database_path)
    with db.transaction(write=True) as repo:
        repo.connection.execute("PRAGMA user_version = 1")
        repo.connection.execute("UPDATE tasks SET sprint_id = NULL WHERE id = ?", (task["id"],))
    with pytest.raises(RuntimeError, match="sprint assignment"):
        db.initialize()
    with db.transaction(write=True) as repo:
        assert repo.connection.execute("PRAGMA user_version").fetchone() == (1,)
        assert repo.get("tasks", task["id"])["sprint_id"] == sprint["id"]
        repo.connection.execute("PRAGMA user_version = 2147483647")
    with pytest.raises(RuntimeError, match="newer"):
        db.initialize()
    with db.transaction() as repo:
        assert repo.connection.execute("PRAGMA user_version").fetchone() == (2147483647,)
