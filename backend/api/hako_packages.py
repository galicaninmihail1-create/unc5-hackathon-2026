"""Private task packages with time-limited, permission-bound receipts."""

import hashlib
from time import time
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from pydantic import Field

from backend.api.auth import Auth, CookieToken, CurrentUser, require_csrf
from backend.api.hako import Key
from backend.api.hako_memory import prevent_caching
from backend.api.lobby_models import LobbyModel
from backend.api.planning import ERRORS, Planning, require_project_member
from backend.api.result_models import ResultWrite
from backend.api.results import MutationReceipt, receipt_link
from backend.services import hako_work_package, sync_feed
from backend.services.errors import DomainError, not_found

router = APIRouter(
    prefix="/projects/{project_id}/work-packages",
    tags=["work-packages"],
    dependencies=[Depends(require_project_member), Depends(require_csrf), Depends(prevent_caching)],
    responses=ERRORS,
)


PackageKind = Literal["task", "starter", "continuation", "integration"]


class PackageWrite(LobbyModel):
    task_id: UUID
    kind: PackageKind = "task"
    tool: Annotated[str, Field(min_length=1, max_length=80)] | None = None


class PackageView(LobbyModel):
    package_id: str
    task_id: UUID
    kind: PackageKind = "task"
    status: Literal["ready"] = "ready"
    version: int
    expires_at: int
    manifest: dict


def _result(identifier: str, task: str, expires: int, manifest: dict) -> dict:
    return {
        "package_id": identifier,
        "task_id": task,
        "kind": manifest["purpose"],
        "expires_at": expires,
        "version": manifest["sources"]["task_version"],
        "manifest": manifest,
    }


def _scope(conn, project: str, actor: str) -> str:
    member, role, epoch = sync_feed.scope_for(conn, project, actor)
    encoded = sync_feed.encode_cursor(
        conn, "private-package-recipient", [project, member, role, epoch]
    )
    return hashlib.sha256(encoded.encode()).hexdigest()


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
        package = hako_work_package.issue(
            conn, str(project_id), user.id, task, tool=body.tool, kind=body.kind
        )
        # Bucket expiry to make immediate identical retries deterministic.
        expires = (int(time()) // 3600 + 24) * 3600
        target = package["manifest"]["target"]
        payload = [
            str(project_id),
            task,
            None if target == "manual" else target,
            expires,
            package["basis_token"],
            _scope(conn, str(project_id), user.id),
            body.kind,
        ]
        identifier = sync_feed.encode_cursor(conn, "private-task-package", payload)
        return _result(identifier, task, expires, package["manifest"])


def _envelope(conn, project, package_id, actor):
    data = sync_feed.decode_cursor(conn, "private-task-package", package_id)
    if len(data) not in {5, 6, 7} or data[0] != project:
        raise not_found("Рабочий пакет")
    if len(data) >= 6 and data[5] != _scope(conn, project, actor):
        raise not_found("Рабочий пакет")
    return data


def _read(conn, actor, package_id, data, now):
    project, task, tool, expires, source_token = data[:5]
    kind = data[6] if len(data) == 7 else "task"
    try:
        manifest = hako_work_package.reopen(
            conn, project, actor, task, source_token, tool=tool, kind=kind
        )
    except DomainError as exc:
        if len(data) == 5 and exc.code == "package_context_changed":
            raise not_found("Рабочий пакет") from None
        raise
    if expires <= now:
        raise DomainError("package_expired", "Срок ссылки истёк.")
    return _result(package_id, task, expires, manifest)


def _read_package(project_id, package_id, user, token, auth) -> dict:
    with auth.database.transaction() as repo:
        conn = repo.connection
        sync_feed.authenticate(conn, user.id, token)
        data = _envelope(conn, str(project_id), package_id, user.id)
        return _read(conn, user.id, package_id, data, int(time()))


PackageId = Annotated[str, Field(min_length=1, max_length=1500)]


@router.get("/{package_id}", response_model=PackageView)
def read_package(
    project_id: UUID, package_id: PackageId, user: CurrentUser, token: CookieToken, auth: Auth
):
    return _read_package(project_id, package_id, user, token, auth)


@router.get("/{package_id}/download", response_model=PackageView)
def download_package(
    project_id: UUID,
    package_id: PackageId,
    version: Annotated[int, Query(ge=1)],
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
):
    package = _read_package(project_id, package_id, user, token, auth)
    if version != package["version"]:
        raise DomainError("version_conflict", "Рабочий пакет изменился.")
    return JSONResponse(
        PackageView.model_validate(package).model_dump(mode="json"),
        headers={
            "Content-Disposition": f'attachment; filename="hakai-{package["kind"]}-package.json"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/{package_id}/reports", response_model=MutationReceipt, status_code=201)
def report_package(
    project_id: UUID,
    package_id: PackageId,
    body: ResultWrite,
    key: Key,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
    service: Planning,
):
    project, actor = str(project_id), user.id
    with auth.database.transaction() as repo:
        sync_feed.authenticate(repo.connection, actor, token)
        data = _envelope(repo.connection, project, package_id, actor)

    def verify(conn):
        data = _envelope(conn, project, package_id, actor)
        package = _read(conn, actor, package_id, data, int(time()))
        if package["version"] != body.expected_version:
            raise DomainError("version_conflict", "Рабочий пакет изменился.")
        hako_work_package.check_material(body.model_dump(mode="json"))

    scope = hashlib.sha256(package_id.encode()).hexdigest()
    receipt = service.change_task(
        project,
        actor,
        data[1],
        body,
        key,
        token,
        request_scope=scope,
        verify_source=verify,
    )
    return receipt_link(receipt, "result")
