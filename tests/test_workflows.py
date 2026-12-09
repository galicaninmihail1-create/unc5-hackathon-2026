from concurrent.futures import ThreadPoolExecutor

import pytest
from conftest import authenticated_client

from backend.main import create_app

PREFIX = "/api/v1"


def project_url(project):
    return f"{PREFIX}/projects/{project['id']}"


def task(client, url, title="Создать API"):
    response = client.post(url + "/tasks", json={"title": title, "assignee": "Денис"})
    assert response.status_code == 201, response.text
    return response.json()


def sprint_plan(task_ids):
    return {
        "name": "Спринт 1",
        "goal": "Показать MVP",
        "start_date": "2026-12-03",
        "end_date": "2026-12-10",
        "task_ids": task_ids,
    }


def test_full_manual_workflow_and_restart(client, project, settings):
    url = project_url(project)
    artifacts = {
        "idea": {
            "problem": "Студентам сложно планировать",
            "ideal_result": "Команда умеет планировать",
        },
        "research_plan": {
            "objectives": ["Проверить потребность в тренере"],
            "hypotheses": [
                {
                    "statement": "Командам нужен помощник",
                    "validation_criteria": "3 из 5 интервью",
                }
            ],
        },
        "user_research": {
            "observations": [
                {
                    "method": "interview",
                    "source": "Обезличенные заметки команды",
                    "findings": "В тестовом сценарии зафиксирована проблема планирования",
                }
            ],
            "needs": ["Понятный план"],
        },
        "smarter": {
            "goals": [
                {
                    "title": "Показать MVP",
                    "specific": "Реализовать ручной цикл проекта",
                    "measurable": "Все этапы доступны через API",
                    "time_bound": "2026-12-10",
                }
            ]
        },
        "canvas": {"problem": "Сложно планировать", "solution": "ИИ-тренер"},
        "story_map": {
            "activities": [
                {
                    "name": "Планирование",
                    "stories": [
                        {
                            "id": "story-1",
                            "role": "Студент",
                            "action": "Создать проект",
                            "benefit": "Начать работу",
                            "priority": "high",
                            "acceptance_criteria": ["Проект сохранён"],
                        }
                    ],
                }
            ]
        },
    }
    for kind, data in artifacts.items():
        response = client.put(
            url + f"/artifacts/{kind}", json={"data": data, "expected_version": 0}
        )
        assert response.status_code == 200, response.text
        assert response.json()["version"] == 1
        assert client.get(url + f"/artifacts/{kind}").json() == response.json()
    generated = client.post(url + "/backlog/from-story-map")
    assert generated.status_code == 200, generated.text
    generated_task = generated.json()["created"][0]
    assert client.post(url + "/backlog/from-story-map").json() == {"created": []}
    manual = task(client, url)
    response = client.post(url + "/sprints", json=sprint_plan([generated_task["id"], manual["id"]]))
    assert response.status_code == 201, response.text
    sprint = response.json()
    sprint_url = url + f"/sprints/{sprint['id']}"
    assert client.patch(sprint_url + "/status", json={"status": "active"}).status_code == 200
    response = client.patch(url + f"/tasks/{manual['id']}", json={"status": "done"})
    assert response.status_code == 200
    reports = {
        "daily": {"member": "Денис", "completed": ["API"], "blockers": ["Нет ключа ИИ"]},
        "demo": {"delivered": ["API"], "acceptance_checks": ["Тесты прошли"]},
        "retro": {"successes": ["Есть API"], "actions": ["Подключить ИИ"]},
    }
    for kind, data in reports.items():
        report = client.post(
            url + f"/ceremonies/{kind}",
            json={
                "sprint_id": sprint["id"],
                "occurred_on": "2026-12-03",
                "data": data,
            },
        )
        assert report.status_code == 201, report.text
        assert len(client.get(url + f"/ceremonies/{kind}").json()) == 1
    progress = client.get(url + "/progress").json()
    assert progress["completion_percent"] == 50
    assert progress["current_sprint"]["done"] == 1
    assert progress["blockers"] == ["Нет ключа ИИ"]
    assert set(progress["saved_artifacts"]) == set(artifacts)
    # A new app instance uses the same disk database, not process-local state.
    with authenticated_client(create_app(settings)) as restarted:
        assert restarted.get(url + "/progress").json() == progress
        assert len(restarted.get(url + "/tasks").json()) == 2
        assert restarted.get(url + "/artifacts/canvas").json()["data"]["solution"] == "ИИ-тренер"
    completed = client.patch(sprint_url + "/status", json={"status": "completed"})
    assert completed.status_code == 200, completed.text
    assert completed.json()["result"]["completion_percent"] == 50
    # Incomplete work can be moved to another sprint; the old result remains factual.
    assert (
        client.post(url + "/sprints", json=sprint_plan([generated_task["id"]])).status_code == 201
    )
    client.patch(url + f"/tasks/{generated_task['id']}", json={"status": "done"})
    assert client.get(url + "/sprints").json()[0]["result"]["completion_percent"] == 50
    assert client.delete(url).status_code == 204
    assert client.get(url).status_code == 404
    with client.app.state.projects.database.transaction() as repo:
        for table in ("tasks", "sprints", "ceremonies", "coach_replies"):
            assert repo.list(table, project["id"]) == []


def test_validation_and_no_fictitious_progress(client, project):
    url = project_url(project)
    progress = client.get(url + "/progress").json()
    assert progress["completion_percent"] is None
    assert progress["current_sprint"] is None
    assert progress["missing_data"]
    assert client.post(PREFIX + "/projects", json={"name": "   "}).status_code == 422
    assert (
        client.post(PREFIX + "/projects", json={"name": "Test", "unexpected": True}).status_code
        == 422
    )
    assert client.patch(url, json={"name": None}).status_code == 422
    assert (
        client.post(url + "/tasks", json={"title": "Test", "status": "invalid"}).status_code == 422
    )
    assert (
        client.post(url + "/tasks", json={"title": "Test", "assignee": "Чужой"}).status_code == 422
    )
    assert (
        client.put(
            url + "/artifacts/user_research",
            json={
                "expected_version": 0,
                "data": {"conclusions": "Выдуманный вывод"},
            },
        ).status_code
        == 422
    )
    assert (
        client.put(
            url + "/artifacts/research_plan",
            json={
                "expected_version": 0,
                "data": {"hypotheses": [{"statement": "Тест", "status": "confirmed"}]},
            },
        ).status_code
        == 422
    )
    assert client.get(url + "/artifacts/canvas").status_code == 404
    assert client.get(url + "/artifacts/unknown").status_code == 422
    assert client.get(PREFIX + "/projects/unknown").status_code == 404
    response = client.post(url + "/tasks", json={"title": ""})
    assert response.json()["error"]["code"] == "validation_error"
    assert "input" not in str(response.json())


def test_version_conflict_including_concurrent_writes(client, project):
    url = project_url(project) + "/artifacts/canvas"

    def save():
        return client.put(url, json={"expected_version": 0, "data": {"problem": "Test"}})

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: save(), range(2)))
    assert sorted(response.status_code for response in responses) == [200, 409]
    assert client.get(url).json()["version"] == 1
    response = client.put(url, json={"expected_version": 1, "data": {"solution": "Обновлено"}})
    assert response.status_code == 200
    assert response.json()["version"] == 2


def test_project_isolation_and_atomic_sprint_creation(client, project):
    url = project_url(project)
    own_task = task(client, url)
    other = client.post(PREFIX + "/projects", json={"name": "Другой"}).json()
    other_url = project_url(other)
    foreign_task = client.post(other_url + "/tasks", json={"title": "Другой"}).json()
    assert (
        client.patch(other_url + f"/tasks/{own_task['id']}", json={"status": "done"}).status_code
        == 404
    )
    assert (
        client.post(
            url + "/sprints", json=sprint_plan([own_task["id"], foreign_task["id"]])
        ).status_code
        == 404
    )
    assert client.get(url + "/sprints").json() == []
    assert client.get(url + "/tasks").json()[0]["sprint_id"] is None
    assert client.patch(url, json={"team": []}).status_code == 422
    assert len(client.get(url).json()["team"]) == 2


def test_sprint_constraints_and_task_release(client, project):
    url = project_url(project)
    first, second = task(client, url, "Первая"), task(client, url, "Вторая")
    sprint = client.post(url + "/sprints", json=sprint_plan([first["id"]])).json()
    other = client.post(url + "/sprints", json=sprint_plan([second["id"]])).json()
    sprint_url = url + f"/sprints/{sprint['id']}"
    assert client.post(url + "/sprints", json=sprint_plan([first["id"]])).status_code == 409
    assert client.patch(sprint_url + "/status", json={"status": "completed"}).status_code == 409
    assert client.delete(url + f"/tasks/{first['id']}").status_code == 409
    assert client.put(sprint_url, json=sprint_plan([])).status_code == 200
    assert client.delete(url + f"/tasks/{first['id']}").status_code == 204
    assert client.patch(sprint_url + "/status", json={"status": "active"}).status_code == 409
    assert client.put(sprint_url, json=sprint_plan([second["id"]])).status_code == 409
    other_url = url + f"/sprints/{other['id']}"
    assert client.patch(other_url + "/status", json={"status": "active"}).status_code == 200
    assert client.put(other_url, json=sprint_plan([])).status_code == 409
    third = task(client, url, "Третья")
    waiting = client.post(url + "/sprints", json=sprint_plan([third["id"]])).json()
    assert (
        client.patch(
            url + f"/sprints/{waiting['id']}/status", json={"status": "active"}
        ).status_code
        == 409
    )
    bad_dates = {**sprint_plan([]), "end_date": "2026-12-01"}
    assert client.post(url + "/sprints", json=bad_dates).status_code == 422
    bad_instruction = {
        **sprint_plan([]),
        "agent_instructions": [
            {
                "task_id": third["id"],
                "prompt": "Do it",
                "expected_result": "Code",
                "verification": ["Tests"],
            }
        ],
    }
    assert client.post(url + "/sprints", json=bad_instruction).status_code == 422


def test_daily_blockers_can_be_resolved(client, project):
    url = project_url(project)
    work = task(client, url)
    sprint = client.post(url + "/sprints", json=sprint_plan([work["id"]])).json()
    client.patch(url + f"/sprints/{sprint['id']}/status", json={"status": "active"})
    payload = {
        "sprint_id": sprint["id"],
        "occurred_on": "2026-12-03",
        "data": {"member": "Денис", "blockers": ["Нет ключа"]},
    }
    report = client.post(url + "/ceremonies/daily", json=payload).json()
    assert client.get(url + "/progress").json()["blockers"] == ["Нет ключа"]
    payload["data"]["blockers"] = []
    assert client.put(url + f"/ceremonies/daily/{report['id']}", json=payload).status_code == 200
    assert client.get(url + "/progress").json()["blockers"] == []
    payload["occurred_on"] = "2027-01-01"
    assert client.post(url + "/ceremonies/daily", json=payload).status_code == 422


def test_linked_story_cannot_be_removed(client, project):
    url = project_url(project)
    story_map = {
        "activities": [
            {
                "name": "Шаг",
                "stories": [
                    {
                        "id": "s1",
                        "role": "Студент",
                        "action": "Создать проект",
                        "benefit": "Начать работу",
                    }
                ],
            }
        ]
    }
    assert (
        client.put(
            url + "/artifacts/story_map",
            json={
                "expected_version": 0,
                "data": story_map,
            },
        ).status_code
        == 200
    )
    task = client.post(url + "/backlog/from-story-map").json()["created"][0]
    removed = {"expected_version": 1, "data": {"activities": []}}
    response = client.put(url + "/artifacts/story_map", json=removed)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "story_in_use"
    assert client.get(url + "/artifacts/story_map").json()["version"] == 1
    assert client.delete(url + f"/tasks/{task['id']}").status_code == 204
    assert client.put(url + "/artifacts/story_map", json=removed).status_code == 200


@pytest.mark.parametrize(
    "origin,allowed",
    [
        ("http://localhost:5173", True),
        ("https://unknown.example", False),
    ],
)
def test_cors(client, origin, allowed):
    response = client.options(
        PREFIX + "/projects",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Content-Type, X-Hakai-CSRF",
        },
    )
    assert (response.headers.get("access-control-allow-origin") == origin) is allowed
    assert response.status_code == (200 if allowed else 400)


def test_openapi_and_health(client):
    assert client.get(PREFIX + "/health").json() == {"status": "ok"}
    schema = client.get("/openapi.json").json()
    assert schema["info"]["version"] == "1.0.0"
    assert "/api/v1/projects/{project_id}/coach" in schema["paths"]
    assert "Canvas" in schema["components"]["schemas"]
    assert client.get("/docs").status_code == 200
