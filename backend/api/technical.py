"""Technical project resources, revisions and integration records."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request

from backend.api.auth import CookieToken, CurrentUser, require_csrf
from backend.api.hako import Key, Limit, Offset
from backend.api.models import ErrorResponse
from backend.api.planning import ERRORS, Planning, require_project_member
from backend.api.technical_body import TechnicalBodyRoute
from backend.api.technical_models import (
    Receipt,
    ResourceState,
    ResultTechnicalContext,
    TechnicalApproval,
    TechnicalImpact,
    TechnicalKind,
    TechnicalOverview,
    TechnicalRevision,
    TechnicalWrite,
)
from backend.services.technical_state import annotation_results, task_technical_basis
from backend.services.technical_workspace import TechnicalService, digest, impact, resource_state

router = APIRouter(
    prefix="/projects/{project_id}",
    dependencies=[Depends(require_csrf), Depends(require_project_member)],
    responses=ERRORS,
    tags=["technical"],
    route_class=TechnicalBodyRoute,
)
BASE = "/technical-workspace"
LIMIT_RESPONSE = {413: {"model": ErrorResponse, "description": "Лимит технических ресурсов"}}


def technical(request: Request) -> TechnicalService:
    return request.app.state.technical


Technical = Annotated[TechnicalService, Depends(technical)]


@router.get(BASE, response_model=TechnicalOverview)
def workspace(
    project_id: str,
    service: Technical,
    user: CurrentUser,
    kind: TechnicalKind | None = None,
    limit: Limit = 30,
    offset: Offset = 0,
) -> dict:
    return service.overview(project_id, user.id, kind, limit, offset)


@router.get("/contracts", response_model=TechnicalOverview)
def contracts(
    project_id: str,
    service: Technical,
    user: CurrentUser,
    limit: Limit = 30,
    offset: Offset = 0,
) -> dict:
    return service.overview(project_id, user.id, "contract", limit, offset)


@router.post(BASE + "/resources", response_model=Receipt, status_code=201, responses=LIMIT_RESPONSE)
def register(
    project_id: str,
    service: Technical,
    user: CurrentUser,
    body: TechnicalWrite,
    key: Key,
    token: CookieToken,
) -> dict:
    return service.mutate(project_id, user.id, key, token, body)


@router.get(BASE + "/resources/{resource_id}", response_model=ResourceState)
def resource(
    project_id: str,
    resource_id: UUID,
    service: Technical,
    user: CurrentUser,
) -> dict:
    return resource_state(service, project_id, user.id, str(resource_id))


@router.get(BASE + "/resources/{resource_id}/revisions", response_model=list[TechnicalRevision])
def history(
    project_id: str,
    resource_id: UUID,
    service: Technical,
    user: CurrentUser,
    limit: Limit = 30,
    offset: Offset = 0,
) -> list:
    return service.history(project_id, user.id, str(resource_id), limit, offset)


@router.post(
    BASE + "/resources/{resource_id}/revisions",
    response_model=Receipt,
    status_code=201,
    responses=LIMIT_RESPONSE,
)
def revise(
    project_id: str,
    resource_id: UUID,
    service: Technical,
    user: CurrentUser,
    body: TechnicalWrite,
    key: Key,
    token: CookieToken,
) -> dict:
    return service.mutate(project_id, user.id, key, token, body, str(resource_id))


@router.post(
    BASE + "/resources/{resource_id}/approve", response_model=Receipt, responses=LIMIT_RESPONSE
)
def approve(
    project_id: str,
    resource_id: UUID,
    service: Technical,
    user: CurrentUser,
    body: TechnicalApproval,
    key: Key,
    token: CookieToken,
) -> dict:
    return service.mutate(project_id, user.id, key, token, body, str(resource_id))


@router.get(BASE + "/revisions/{revision_id}", response_model=TechnicalRevision)
def detail(project_id: str, revision_id: UUID, service: Technical, user: CurrentUser) -> dict:
    return service.detail(project_id, user.id, str(revision_id))


@router.get(BASE + "/revisions/{revision_id}/impact", response_model=TechnicalImpact)
def affected(project_id: str, revision_id: UUID, service: Technical, user: CurrentUser) -> dict:
    return impact(service, project_id, user.id, str(revision_id))


@router.get("/results/{revision_id}/technical-context", response_model=ResultTechnicalContext)
def result_context(
    project_id: str, revision_id: UUID, user: CurrentUser, service: Planning
) -> dict:
    with service.result_access(project_id, user.id, revision_id=str(revision_id)) as (
        conn,
        task,
        _,
        _,
        _,
    ):
        contracts, bindings = task_technical_basis(conn, project_id)
        binding, current = bindings.get(str(revision_id), ({}, True))
        provenance = "review_basis" if binding else "none"
        if str(revision_id) in annotation_results(conn, project_id):
            provenance = "historical_annotation"
            current = False
        required = contracts.get(task["id"], set())
        public = {
            field: binding.get(field, [])
            for field in ("component_revisions", "contract_revisions", "artifact_revisions")
        }
        public["basis_provenance"] = provenance
        public["required_contract_revisions"] = sorted(required)
        public["current"] = current and required <= set(public["contract_revisions"])
        public["result_id"] = str(revision_id)
        return public | {"context_fingerprint": digest(public)}
