from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient

from backend.config import Settings
from backend.main import create_app

CSRF = {"X-Hakai-CSRF": "1"}
CREDENTIALS = {"username": "fixture_owner", "password": "fixture-password-for-tests"}


@contextmanager
def authenticated_client(app, **kwargs):
    with TestClient(app, base_url="https://testserver", headers=CSRF, **kwargs) as client:
        response = client.post(
            "/api/v1/auth/register", json=CREDENTIALS | {"display_name": "Fixture owner"}
        )
        if response.status_code == 409:
            response = client.post("/api/v1/auth/login", json=CREDENTIALS)
        assert response.status_code in {200, 201}, response.text
        yield client


@pytest.fixture
def settings(tmp_path):
    return Settings(database_path=str(tmp_path / "test.sqlite3"))


@pytest.fixture
def client(settings):
    with authenticated_client(create_app(settings)) as client:
        yield client


@pytest.fixture
def project(client):
    response = client.post(
        "/api/v1/projects",
        json={
            "name": "ИИ-тренер",
            "description": "Помощник студенческой команды",
            "team": [{"name": "Денис", "role": "backend"}, {"name": "Айдар", "role": "backend"}],
        },
    )
    assert response.status_code == 201, response.text
    return response.json()
