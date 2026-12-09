from conftest import authenticated_client

from backend.api.models import Canvas, CoachAdvice
from backend.main import create_app


def test_partial_coach_draft_keeps_fields_and_detects_concurrent_edit(settings):
    class Provider:
        async def advise(self, mode, message, context):
            from backend.api.models import ArtifactKind, ArtifactWrite

            project_id = context["project"]["id"]
            app.state.projects.save_artifact(
                project_id,
                ArtifactKind.CANVAS,
                ArtifactWrite(expected_version=1, data={"problem": "Более новая правка"}),
            )
            return CoachAdvice(summary="Предложение", draft={"solution": "Новая идея"})

    app = create_app(settings, Provider())
    with authenticated_client(app) as client:
        project = client.post("/api/v1/projects", json={"name": "Проект"}).json()
        root = f"/api/v1/projects/{project['id']}"
        url = root + "/artifacts/canvas"
        original = Canvas(problem="Проблема", risks=["Риск"]).model_dump()
        assert client.put(url, json={"data": original, "expected_version": 0}).status_code == 200
        response = client.post(
            root + "/coach", json={"mode": "canvas", "message": "Улучши решение"}
        )
        assert response.status_code == 200
        reply = response.json()
        assert reply["advice"]["draft"] == original | {"solution": "Новая идея"}
        assert reply["base_version"] == 1
        assert client.get(root + "/coach").json()[0]["base_version"] == 1
        assert (
            client.put(
                url,
                json={"data": reply["advice"]["draft"], "expected_version": reply["base_version"]},
            ).status_code
            == 409
        )
        assert client.get(url).json()["data"]["problem"] == "Более новая правка"


def test_replanning_preserves_daily_and_task_timestamp(client, project):
    root = f"/api/v1/projects/{project['id']}"
    work = client.post(root + "/tasks", json={"title": "Проверка"}).json()
    plan = {
        "name": "Неделя",
        "goal": "Демо",
        "start_date": "2026-12-01",
        "end_date": "2026-12-07",
        "task_ids": [work["id"]],
    }
    sprint = client.post(root + "/sprints", json=plan).json()
    url = root + "/sprints/" + sprint["id"]
    task_before = client.get(root + "/tasks").json()[0]
    assert (
        client.post(
            root + "/ceremonies/daily",
            json={
                "sprint_id": sprint["id"],
                "occurred_on": "2026-12-02",
                "data": {"member": "Денис"},
            },
        ).status_code
        == 201
    )
    assert client.put(url, json=plan | {"start_date": "2026-12-03"}).status_code == 409
    assert client.get(root + "/sprints").json()[0] == sprint
    assert client.put(url, json=plan | {"name": "Новый план"}).status_code == 200
    assert client.get(root + "/tasks").json()[0] == task_before


def test_project_pagination(client):
    for name in ("А", "Б", "В"):
        assert client.post("/api/v1/projects", json={"name": name}).status_code == 201
    assert [p["name"] for p in client.get("/api/v1/projects?offset=1&limit=1").json()] == ["Б"]
    assert client.get("/api/v1/projects?offset=99999999999999999999").json() == []


def test_swagger_assets_are_served_locally(client):
    html = client.get("/docs").text
    assert "cdn.jsdelivr.net" not in html
    for path in ("/static/swagger/swagger-ui-bundle.js", "/static/swagger/swagger-ui.css"):
        response = client.get(path)
        assert response.status_code == 200
        assert len(response.content) > 10000
        assert path in html
