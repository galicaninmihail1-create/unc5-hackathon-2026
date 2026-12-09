from pathlib import Path

import pytest
from conftest import authenticated_client

from backend.main import create_app


def test_artifact_version_requires_an_integer(client, project):
    url = f"/api/v1/projects/{project['id']}/artifacts/canvas"
    payload = {"data": {"value": "Оригинал"}, "expected_version": 0}
    assert client.put(url, json=payload | {"expected_version": False}).status_code == 422
    assert client.get(url).status_code == 404
    first = client.put(url, json=payload)
    assert first.status_code == 200
    for version in (True, "1"):
        invalid = {"expected_version": version, "data": {"value": "Другое значение"}}
        assert client.put(url, json=invalid).status_code == 422
    assert client.get(url).json() == first.json()


@pytest.mark.parametrize("invalid_date", [0, "0", "2024-02-29T00:00:00Z", "2026-02-29"])
def test_only_calendar_dates_can_be_saved(client, project, invalid_date):
    root = f"/api/v1/projects/{project['id']}"
    plan = {"name": "Спринт", "goal": "Демо", "start_date": "2024-02-29", "end_date": "2024-03-01"}
    assert (
        client.post(root + "/sprints", json=plan | {"start_date": invalid_date}).status_code == 422
    )
    assert client.get(root + "/sprints").json() == []
    sprint = client.post(root + "/sprints", json=plan)
    assert sprint.status_code == 201
    assert sprint.json()["start_date"] == "2024-02-29"
    report = {"sprint_id": sprint.json()["id"], "occurred_on": invalid_date, "data": {}}
    assert client.post(root + "/ceremonies/demo", json=report).status_code == 422
    goal = {"title": "Демо", "time_bound": invalid_date}
    result = client.put(
        root + "/artifacts/smarter", json={"data": {"goals": [goal]}, "expected_version": 0}
    )
    assert result.status_code == 422
    assert result.json()["error"]["details"][0]["location"] == ["goals", 0, "time_bound"]


def test_health_checks_readable_project_storage(client, settings):
    path = Path(settings.database_path)
    path.rename(path.with_suffix(".backup"))
    health = client.get("/api/v1/health")
    assert health.status_code == 503
    assert health.json()["error"]["code"] == "database_unavailable"
    path.with_suffix(".backup").replace(path)
    assert client.get("/api/v1/health").json() == {"status": "ok"}


def test_openapi_patch_matches_nullable_fields(client):
    models = client.get("/openapi.json").json()["components"]["schemas"]
    for model in ("ProjectUpdate", "TaskUpdate"):
        assert not models[model].get("required")
        for field, schema in models[model]["properties"].items():
            allows_null = {"type": "null"} in schema.get("anyOf", [])
            assert allows_null == (field == "assignee")
    assert models["ProjectUpdate"]["properties"]["team"]["maxItems"] == 50


def test_swagger_works_under_application_prefix(settings):
    prefix = "/trainer"
    with authenticated_client(create_app(settings), root_path=prefix) as client:
        page = client.get(prefix + "/docs")
        assert page.status_code == 200
        for path in (
            "/openapi.json",
            "/static/swagger/swagger-ui-bundle.js",
            "/static/swagger/swagger-ui.css",
            "/docs/oauth2-redirect",
        ):
            assert prefix + path in page.text
            assert client.get(prefix + path).status_code == 200
