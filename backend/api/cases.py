"""Authenticated case and requirements endpoints."""

import asyncio
import re
from threading import BoundedSemaphore
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.routing import APIRoute
from python_multipart.exceptions import MultipartParseError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import ClientDisconnect

from backend.api.auth import (
    CookieToken,
    CurrentUser,
    project_access,
    project_membership,
    require_csrf,
)
from backend.api.case_models import (
    ApproveRequirements,
    CaseSummary,
    CaseVersion,
    DraftWrite,
    ManualCase,
    RequirementRevision,
    RequirementsState,
    RevisionSummary,
)
from backend.services.auth import ProjectRole
from backend.services.case_documents import MAX_FILE
from backend.services.cases import CaseService
from backend.services.errors import DomainError


class BoundedCaseRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()
        if self.path.endswith("/case/upload") or self.methods.isdisjoint({"POST", "PUT"}):
            return handler

        async def bounded(request: Request):
            size = 0

            async def receive():
                nonlocal size
                message = await request.receive()
                size += len(message.get("body", b""))
                if size > 6 * 1024**2:
                    raise HTTPException(413, "Запрос превышает лимит размера.")
                return message

            return await handler(Request(request.scope, receive))

        return bounded


router = APIRouter(
    prefix="/projects/{project_id}",
    dependencies=[Depends(require_csrf), Depends(project_membership)],
    tags=["case"],
    route_class=BoundedCaseRoute,
)
_UPLOADS = BoundedSemaphore(2)


def case_service(request: Request) -> CaseService:
    return request.app.state.cases


Service = Annotated[CaseService, Depends(case_service)]
Role = Annotated[ProjectRole, Depends(project_access)]
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0, le=2**31 - 1)]
IdempotencyKey = Annotated[str, Header(pattern=r"^[A-Za-z0-9._:-]{1,100}$")]


class CaseFormParser(MultiPartParser):
    complete = False

    def on_end(self) -> None:
        self.complete = True

    async def parse(self):
        try:
            form = await super().parse()
            if not self.complete:
                raise MultiPartException("Incomplete multipart")
            return form
        except BaseException:
            for file in self._files_to_close_on_error:
                file.close()
            raise


async def _upload(request: Request) -> tuple[str, bytes, int]:
    if (
        request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        != "multipart/form-data"
    ):
        raise DomainError("invalid_multipart", "Используйте multipart/form-data.", 415)

    async def bounded_stream():
        consumed = 0
        async for chunk in request.stream():
            consumed += len(chunk)
            if consumed > MAX_FILE + 16_384:
                raise DomainError("file_too_large", "Запрос превышает лимит размера.", 413)
            yield chunk

    try:
        async with asyncio.timeout(15):
            form = await CaseFormParser(
                request.headers, bounded_stream(), max_files=1, max_fields=1, max_part_size=32
            ).parse()
    except (MultiPartException, MultipartParseError, ClientDisconnect, ValueError):
        raise DomainError("invalid_multipart", "Некорректная multipart-загрузка.", 400) from None
    except TimeoutError:
        raise DomainError("upload_timeout", "Истекло время приёма файла.", 408) from None
    try:
        file, version = form.get("file"), form.get("expected_version")
        if (
            set(form) != {"file", "expected_version"}
            or not isinstance(file, UploadFile)
            or not isinstance(version, str)
            or not re.fullmatch(r"[0-9]{1,16}", version)
        ):
            raise DomainError(
                "invalid_multipart", "Передайте файл и целочисленный expected_version.", 422
            )
        raw = await file.read(MAX_FILE + 1)
        return file.filename or "", raw, int(version)
    finally:
        await form.close()


@router.get("/case", response_model=CaseVersion)
def current_case(project_id: str, service: Service) -> dict:
    return service.get_case(project_id)


@router.post("/case/manual", response_model=CaseVersion, status_code=201)
def manual_case(project_id: str, body: ManualCase, user: CurrentUser, service: Service) -> dict:
    return service.manual(project_id, user.id, body)


@router.post(
    "/case/upload",
    response_model=CaseVersion,
    status_code=201,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "multipart/form-data": {
                    "schema": {
                        "type": "object",
                        "required": ["file", "expected_version"],
                        "properties": {
                            "file": {"type": "string", "format": "binary"},
                            "expected_version": {"type": "integer", "minimum": 0},
                        },
                    }
                }
            },
        }
    },
)
async def upload_case(
    request: Request,
    project_id: str,
    user: CurrentUser,
    service: Service,
    token: CookieToken,
) -> dict:
    await run_in_threadpool(service.require_case_access, project_id, user.id)
    if not _UPLOADS.acquire(blocking=False):
        raise DomainError("upload_busy", "Сервер уже обрабатывает файлы. Повторите позже.", 429)
    try:
        filename, raw, expected = await _upload(request)
        return await run_in_threadpool(
            service.upload, project_id, user.id, expected, filename, raw, token
        )
    finally:
        _UPLOADS.release()


@router.get("/case/versions", response_model=list[CaseSummary])
def case_versions(project_id: str, service: Service, limit: Limit = 50, offset: Offset = 0) -> list:
    return service.case_history(project_id, limit, offset)


@router.get("/case/versions/{version_id}", response_model=CaseVersion)
def case_version(project_id: str, version_id: str, service: Service) -> dict:
    return service.get_case(project_id, version_id)


@router.get("/requirements", response_model=RequirementsState)
def requirements(project_id: str, service: Service, role: Role) -> dict:
    return service.state(project_id, role)


@router.put("/requirements/draft", response_model=RequirementRevision)
def save_draft(project_id: str, body: DraftWrite, user: CurrentUser, service: Service) -> dict:
    return service.save_draft(project_id, user.id, body)


@router.post(
    "/requirements/approve",
    response_model=RequirementRevision,
    dependencies=[Depends(project_access)],
)
def approve(
    project_id: str,
    body: ApproveRequirements,
    user: CurrentUser,
    service: Service,
    idempotency_key: IdempotencyKey,
) -> dict:
    return service.approve(project_id, user.id, idempotency_key, body)


@router.get("/requirements/versions", response_model=list[RevisionSummary])
def requirement_versions(
    project_id: str,
    service: Service,
    role: Role,
    limit: Limit = 50,
    offset: Offset = 0,
) -> list:
    return service.history(project_id, role, limit, offset)


@router.get("/requirements/versions/{version_id}", response_model=RequirementRevision)
def requirement_version(project_id: str, version_id: str, service: Service, role: Role) -> dict:
    return service.get_revision(project_id, role, version_id)
