import pytest
from fastapi.testclient import TestClient

from backend.config import Settings
from backend.main import create_app


@pytest.fixture
def settings(tmp_path):
    return Settings(database_path=str(tmp_path / "test.sqlite3"))


@pytest.fixture
def client(settings):
    with TestClient(create_app(settings)) as client:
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
