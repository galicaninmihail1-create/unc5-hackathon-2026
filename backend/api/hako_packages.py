"""Private task packages with time-limited, permission-bound receipts."""

from time import time
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import Field

from backend.api.auth import Auth, CookieToken, CurrentUser, require_csrf
from backend.api.hako_memory import prevent_caching
from backend.api.lobby_models import LobbyModel
from backend.api.planning import ERRORS, require_project_member
from backend.services import hako_work_package, sync_feed
from backend.services.errors import DomainError

router = APIRouter(
    prefix="/projects/{project_id}/work-packages",
    tags=["work-packages"],
    dependencies=[Depends(require_project_member), Depends(require_csrf), Depends(prevent_caching)],
    responses=ERRORS,
)


class PackageWrite(LobbyModel):
    task_id: UUID
    kind: Literal["task"] = "task"
    tool: Annotated[str, Field(min_length=1, max_length=80)] | None = None


class PackageView(LobbyModel):
    package_id: str
    task_id: UUID
    kind: Literal["task"] = "task"
    status: Literal["ready"] = "ready"
    version: int
    expires_at: int
    manifest: dict


def _result(identifier: str, task: str, expires: int, manifest: dict) -> dict:
    return {
        "package_id": identifier,
        "task_id": task,
        "expires_at": expires,
        "version": manifest["sources"]["task_version"],
        "manifest": manifest,
    }


@router.post("", response_model=PackageView, status_code=200)
def request_package(
    project_id: UUID,
    body: PackageWrite,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
):
    """Build a stateless private projection; replay has no write or job side effects."""
    with auth.database.transaction() as repo:
        conn = repo.connection
        sync_feed.authenticate(conn, user.id, token)
        task = str(body.task_id)
        package = hako_work_package.issue(conn, str(project_id), user.id, task, tool=body.tool)
        # Bucket expiry to make immediate identical retries deterministic.
        expires = (int(time()) // 3600 + 24) * 3600
        target = package["manifest"]["target"]
        payload = [
            str(project_id),
            task,
            None if target == "manual" else target,
            expires,
            package["basis_token"],
        ]
        identifier = sync_feed.encode_cursor(conn, "private-task-package", payload)
        return _result(identifier, task, expires, package["manifest"])


@router.get("/{package_id}", response_model=PackageView)
def read_package(
    project_id: UUID,
    package_id: Annotated[str, Field(min_length=1, max_length=1500)],
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
):
    with auth.database.transaction() as repo:
        conn = repo.connection
        sync_feed.authenticate(conn, user.id, token)
        data = sync_feed.decode_cursor(conn, "private-task-package", package_id)
        if len(data) != 5 or data[0] != str(project_id):
            raise DomainError("package_context_changed", "Основание рабочего пакета изменилось.")
        project, task, tool, expires, source_token = data
        if expires <= int(time()):
            raise DomainError("package_expired", "Срок ссылки истёк.")
        manifest = hako_work_package.reopen(conn, project, user.id, task, source_token, tool=tool)
        return _result(package_id, task, expires, manifest)
