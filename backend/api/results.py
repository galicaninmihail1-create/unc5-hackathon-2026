"""Working task reports and scoped, download-only attachments."""

from functools import partial
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from starlette.concurrency import run_in_threadpool

from backend.api.auth import CookieToken, CurrentUser
from backend.api.hako import JOB_UNAVAILABLE_RESPONSE, Jobs, JobView, Key, Limit, Offset
from backend.api.lobby_models import LobbyModel
from backend.api.models import ErrorResponse
from backend.api.plan_models import ExpectedVersion
from backend.api.planning import Planning, require_project_member
from backend.api.result_models import (
    CriterionReview,
    Evidence,
    EvidenceWrite,
    ResultRevision,
    ResultWrite,
    ReviewWrite,
)
from backend.api.verification_models import CriticalDecisionWrite, CriticalReviewState
from backend.services.errors import DomainError
from backend.services.result_files import checked_file
from backend.services.task_results import FILE_LIMIT

router = APIRouter(dependencies=[Depends(require_project_member)])
TASK_RESULTS = "/plan/tasks/{task_id}/results"
REVISION = "/results/{revision_id}"
AttachmentName = Annotated[str, Query(min_length=1, max_length=255)]


class MutationReceipt(LobbyModel):
    id: UUID
    task_version: int


@router.get(TASK_RESULTS, response_model=list[ResultRevision])
def revisions(
    project_id: str,
    task_id: UUID,
    service: Planning,
    user: CurrentUser,
    limit: Limit = 30,
    offset: Offset = 0,
) -> list:
    return service.result_revisions(project_id, user.id, str(task_id), limit, offset)


@router.post(TASK_RESULTS, response_model=MutationReceipt, status_code=201)
def create_result(
    project_id: str,
    task_id: UUID,
    service: Planning,
    user: CurrentUser,
    body: ResultWrite,
    key: Key,
    token: CookieToken,
) -> dict:
    receipt = service.change_task(project_id, user.id, str(task_id), body, key, token)
    return receipt_link(receipt, "result")


@router.get(REVISION, response_model=ResultRevision)
def result(project_id: str, revision_id: UUID, service: Planning, user: CurrentUser) -> dict:
    return service.result_revision(project_id, user.id, str(revision_id))


@router.get(REVISION + "/reviews", response_model=list[CriterionReview])
def reviews(
    project_id: str,
    revision_id: UUID,
    service: Planning,
    user: CurrentUser,
    limit: Limit = 30,
    offset: Offset = 0,
) -> list:
    return service.result_reviews(project_id, user.id, str(revision_id), limit, offset)


def receipt_link(receipt: dict, kind: str) -> dict:
    return {
        "id": next(link["id"] for link in receipt["history"][-1]["links"] if link["kind"] == kind),
        "task_version": receipt["version"],
    }


@router.post(REVISION + "/reviews", response_model=MutationReceipt, status_code=201)
def review(
    project_id: str,
    revision_id: UUID,
    service: Planning,
    user: CurrentUser,
    body: ReviewWrite,
    key: Key,
    token: CookieToken,
) -> dict:
    receipt = service.change_task(
        project_id, user.id, None, body, key, token, revision_id=str(revision_id)
    )
    return receipt_link(receipt, "review")


@router.get(REVISION + "/evidence", response_model=list[Evidence])
def evidence(
    project_id: str,
    revision_id: UUID,
    service: Planning,
    user: CurrentUser,
    limit: Limit = 30,
    offset: Offset = 0,
) -> list:
    return service.result_evidence(project_id, user.id, str(revision_id), limit, offset)


@router.post(REVISION + "/evidence", response_model=MutationReceipt, status_code=201)
def add_evidence(
    project_id: str,
    revision_id: UUID,
    service: Planning,
    user: CurrentUser,
    body: EvidenceWrite,
    key: Key,
    token: CookieToken,
) -> dict:
    receipt = service.change_task(
        project_id, user.id, None, body, key, token, revision_id=str(revision_id)
    )
    return receipt_link(receipt, "evidence")


@router.post(
    REVISION + "/attachments",
    response_model=MutationReceipt,
    status_code=201,
    responses={
        413: {"model": ErrorResponse, "description": "Размер файла или квота хранения"},
        415: {"model": ErrorResponse, "description": "Формат или сигнатура файла"},
    },
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/octet-stream": {"schema": {"type": "string", "format": "binary"}},
            },
        }
    },
)
async def upload(
    project_id: str,
    revision_id: UUID,
    service: Planning,
    user: CurrentUser,
    request: Request,
    key: Key,
    token: CookieToken,
    criterion_id: UUID,
    filename: AttachmentName,
    expected_version: Annotated[int, Query(ge=0)],
) -> dict:
    revision = str(revision_id)
    await run_in_threadpool(service.check_result_upload, project_id, user.id, revision)
    declared = request.headers.get("content-length")
    if declared is not None and (not declared.isascii() or not declared.isdecimal()):
        raise DomainError("invalid_content_length", "Некорректная длина запроса.", 422)
    if declared and (len(declared) > 10 or int(declared) > FILE_LIMIT):
        raise DomainError("attachment_size", "Размер файла ограничен 2 МиБ.", 413)
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > FILE_LIMIT:
            raise DomainError("attachment_size", "Размер файла ограничен 2 МиБ.", 413)
        data.extend(chunk)
    file = await run_in_threadpool(checked_file, filename, bytes(data))
    body = EvidenceWrite(expected_version=expected_version, criterion_id=criterion_id, kind="file")
    receipt = await run_in_threadpool(
        partial(
            service.change_task,
            project_id,
            user.id,
            None,
            body,
            key,
            token,
            revision_id=revision,
            file=file,
        )
    )
    return receipt_link(receipt, "evidence")


@router.get(
    REVISION + "/attachments/{evidence_id}",
    response_class=Response,
    responses={
        200: {
            "content": {
                "application/octet-stream": {
                    "schema": {"type": "string", "format": "binary"},
                }
            }
        }
    },
)
def download(
    project_id: str,
    revision_id: UUID,
    evidence_id: UUID,
    service: Planning,
    user: CurrentUser,
    token: CookieToken,
) -> Response:
    meta, data = service.result_file(project_id, user.id, str(revision_id), str(evidence_id), token)
    return Response(
        data,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f'attachment; filename="{meta["filename"]}"',
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
            "Cache-Control": "private, no-store",
        },
    )


@router.get(REVISION + "/critical-review", response_model=CriticalReviewState)
def critical_state(
    project_id: str,
    revision_id: UUID,
    service: Planning,
    user: CurrentUser,
) -> dict:
    return service.critical_review_state(project_id, user.id, str(revision_id))


@router.post(
    REVISION + "/critical-review",
    status_code=202,
    response_model=JobView,
    response_model_exclude_unset=True,
    responses=JOB_UNAVAILABLE_RESPONSE,
)
def start_critical_review(
    project_id: str,
    revision_id: UUID,
    user: CurrentUser,
    jobs: Jobs,
    key: Key,
    token: CookieToken,
    body: ExpectedVersion,
) -> dict:
    return jobs.request_result_review(
        project_id, user.id, str(revision_id), body.expected_version, key, token
    )


@router.post(
    REVISION + "/critical-review/decisions", response_model=MutationReceipt, status_code=201
)
def sign_critical(
    project_id: str,
    revision_id: UUID,
    user: CurrentUser,
    service: Planning,
    key: Key,
    token: CookieToken,
    body: CriticalDecisionWrite,
) -> dict:
    receipt = service.change_task(
        project_id,
        user.id,
        None,
        body,
        key,
        token,
        revision_id=str(revision_id),
    )
    return receipt_link(receipt, "critical_review")
