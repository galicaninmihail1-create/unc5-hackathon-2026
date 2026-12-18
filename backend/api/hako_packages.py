"""Private task packages with time-limited, permission-bound receipts."""

import hashlib
from time import time
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Response
from fastapi.responses import JSONResponse
from pydantic import Field, StrictBool

from backend.api.auth import Auth, CookieToken, CurrentUser, require_csrf
from backend.api.hako import Key
from backend.api.hako_memory import prevent_caching
from backend.api.lobby_models import LobbyModel
from backend.api.planning import ERRORS, Planning, require_project_member
from backend.api.result_models import ResultWrite
from backend.api.results import MutationReceipt, receipt_link
from backend.services import hako_work_package, package_delivery, package_handoffs, sync_feed
from backend.services.errors import DomainError, not_found

router = APIRouter(
    prefix="/projects/{project_id}/work-packages",
    tags=["work-packages"],
    dependencies=[Depends(require_project_member), Depends(require_csrf), Depends(prevent_caching)],
    responses=ERRORS,
)


PackageKind = Literal["task", "starter", "continuation", "integration"]


class Handoff(LobbyModel):
    transition: Literal[
        "backend_frontend",
        "design_frontend",
        "analysis_development",
        "development_qa",
        "ai_backend",
        "team_presentation",
    ]
    task_id: UUID
    from_task_id: UUID
    from_member_id: UUID
    to_member_id: UUID
    basis: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class PackageOffer(LobbyModel):
    kind: PackageKind
    task_id: UUID
    reason: str
    handoff: Handoff | None = None


class PackageWrite(LobbyModel):
    handoff: Handoff | None = None
    previous_package_id: Annotated[str, Field(min_length=1, max_length=1500)] | None = None
    previous_context_confirmed: StrictBool = False
    task_id: UUID
    kind: PackageKind = "task"
    tool: Annotated[str, Field(min_length=1, max_length=80)] | None = None


class PackageStatus(LobbyModel):
    package_id: str
    task_id: UUID
    kind: PackageKind
    status: Literal["ready", "stale"]
    version: int | None
    expires_at: int
    allowed_actions: list[str]


class PackageView(LobbyModel):
    package_id: str
    task_id: UUID
    kind: PackageKind = "task"
    status: Literal["ready"] = "ready"
    version: int
    expires_at: int
    manifest: dict
    source_refs: dict
    allowed_actions: list[str]


def _result(identifier: str, task: str, expires: int, manifest: dict) -> dict:
    return {
        "package_id": identifier,
        "task_id": task,
        "kind": manifest["purpose"],
        "expires_at": expires,
        "version": manifest["sources"]["task_version"],
        "manifest": manifest,
        "source_refs": manifest["sources"],
        "allowed_actions": ["download", "revoke"] if identifier.startswith("p2.") else ["download"],
    }


def _scope(conn, project: str, actor: str) -> str:
    member, role, epoch = sync_feed.scope_for(conn, project, actor)
    encoded = sync_feed.encode_cursor(
        conn, "private-package-recipient", [project, member, role, epoch]
    )
    return hashlib.sha256(encoded.encode()).hexdigest()


@router.get("", response_model=list[PackageStatus])
def issued_packages(
    project_id: UUID,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
    limit: Annotated[int, Query(ge=1, le=50)] = 30,
    offset: Annotated[int, Query(ge=0, le=2**31 - 1)] = 0,
) -> list[dict]:
    with auth.database.transaction(write=True) as repo:
        conn = repo.connection
        sync_feed.authenticate(conn, user.id, token)
        return package_delivery.listing(conn, str(project_id), user.id, int(time()), limit, offset)


@router.get("/offers", response_model=list[PackageOffer], response_model_exclude_none=True)
def offers(project_id: UUID, user: CurrentUser, token: CookieToken, auth: Auth):
    with auth.database.transaction() as repo:
        conn = repo.connection
        sync_feed.authenticate(conn, user.id, token)
        member, _, _ = sync_feed.scope_for(conn, str(project_id), user.id)
        return package_handoffs.Offers(conn, str(project_id)).for_member(member)


def _delivered(data):
    return _result(data["package_id"], data["task_id"], data["expires_at"], data["manifest"])


@router.post("", response_model=PackageView, status_code=200)
def request_package(
    project_id: UUID,
    body: PackageWrite,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
    key: Annotated[
        str | None, Header(alias="Idempotency-Key", pattern=r"^[A-Za-z0-9._:-]{1,100}$")
    ] = None,
):
    """Build only on request. Store the short-lived source and section fingerprints."""
    with auth.database.transaction(write=True) as repo:
        conn = repo.connection
        sync_feed.authenticate(conn, user.id, token)
        return _delivered(
            package_delivery.issue(conn, str(project_id), user.id, body, key, int(time()))
        )


def _envelope(conn, project, package_id, actor):
    if package_id.startswith("p2."):
        record = package_delivery.receipt(conn, project, package_id, actor)
        return [project, record["task_id"], record]
    data = sync_feed.decode_cursor(conn, "private-task-package", package_id)
    if len(data) not in {5, 6, 7} or data[0] != project:
        raise not_found("Рабочий пакет")
    if len(data) >= 6 and data[5] != _scope(conn, project, actor):
        raise not_found("Рабочий пакет")
    return data


def _read(conn, actor, package_id, data, now):
    if package_id.startswith("p2."):
        return _delivered(package_delivery.read(conn, data[2], actor, now))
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
    # Do not let a WAL writer revoke this receipt between session and source checks.
    with auth.database.transaction(write=True) as repo:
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


@router.delete("/{package_id}", status_code=204)
def revoke_package(
    project_id: UUID, package_id: PackageId, user: CurrentUser, token: CookieToken, auth: Auth
):
    with auth.database.transaction(write=True) as repo:
        conn = repo.connection
        sync_feed.authenticate(conn, user.id, token)
        package_delivery.revoke(conn, str(project_id), package_id, user.id, int(time()))
    return Response(status_code=204)
