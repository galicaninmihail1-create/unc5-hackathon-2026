import pytest
from test_auth import browser, register
from test_execution import add, decision, materialize, route
from test_lobby import joined
from test_planning import create_app
from test_verification import require

from backend.services import hako_work_package
from backend.services.errors import DomainError


def test_task_package_is_scoped_and_stale_after_task_update(settings):
    app = create_app(settings)
    db = app.state.auth.database
    with browser(app) as lead, browser(app) as other:
        actor = register(lead, "lead").json()["id"]
        outsider = register(other, "other").json()["id"]
        path, approved, (task, _) = materialize(lead)
        joined(lead, other, path)
        project = path.rsplit("/", 1)[-1]
        task_id = task["id"]
        with db.transaction() as repo:
            conn = repo.connection
            package = hako_work_package.issue(conn, project, actor, task_id, tool="Кодекс")
            manifest = package["manifest"]
            assert manifest["target"] == "codex"
            assert manifest["sources"]["plan_id"] == approved["id"]
            assert manifest["sources"]["task_version"] == task["version"]
            assert manifest["acceptance_criteria"]
            assert "changed_files" in manifest["report_fields"]
            token = package["basis_token"]
            assert (
                hako_work_package.reopen(conn, project, actor, task_id, token, tool="Codex")
                == manifest
            )
            with pytest.raises(DomainError, match="найти"):
                hako_work_package.reopen(conn, project, outsider, task_id, token, tool="Codex")
            with pytest.raises(DomainError, match="Уточните инструмент"):
                hako_work_package.issue(conn, project, actor, task_id, tool="Unconfirmed alias")

        url = route(path, task)
        require(decision(lead, url, "start", 1), 200)
        changed = require(add(lead, url, 2, "Needs verification"), 200)
        with db.transaction() as repo:
            conn = repo.connection
            with pytest.raises(DomainError, match="изменилось"):
                hako_work_package.reopen(conn, project, actor, task_id, token, tool="Codex")
            new = hako_work_package.issue(conn, project, actor, task_id)
            assert new["manifest"]["target"] == "manual"
            assert new["manifest"]["sources"]["task_version"] == changed["version"]
