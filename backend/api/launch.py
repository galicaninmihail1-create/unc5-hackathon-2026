"""Authenticated project-launch workflows."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request

from backend.api.auth import Auth, CurrentUser, project_access, project_membership, require_csrf
from backend.api.hako import JOB_UNAVAILABLE_RESPONSE, Jobs, JobView, Key, Start
from backend.api.launch_models import (
    ConceptDecision,
    ConceptsWrite,
    Decision,
    Feedback,
    PassportWrite,
    RolesWrite,
)
from backend.services.errors import not_found
from backend.services.launch import LaunchService
from backend.services.lobby import LobbyService

router = APIRouter(
    prefix="/projects/{project_id}", dependencies=[Depends(require_csrf)], tags=["launch"]
)
protected = APIRouter(dependencies=[Depends(project_access)])


def launch_service(request: Request) -> LaunchService:
    return request.app.state.launch


def lobby_service(request: Request) -> LobbyService:
    return request.app.state.lobby


Service = Annotated[LaunchService, Depends(launch_service)]
Lobby = Annotated[LobbyService, Depends(lobby_service)]
Limit = Annotated[int, Query(ge=1, le=50)]
Offset = Annotated[int, Query(ge=0, le=2**31 - 1)]


def can_give_feedback(project_id: str, user: CurrentUser, auth: Auth) -> None:
    auth.project_role(user.id, project_id)


@router.post("/working-roles/feedback", dependencies=[Depends(can_give_feedback)])
def feedback(
    project_id: str, user: CurrentUser, body: Feedback, service: Service, key: Key
) -> dict:
    return service.feedback(project_id, user.id, key, body)


@protected.get("/launch")
def launch(project_id: str, user: CurrentUser, service: Lobby) -> dict:
    result = service.snapshot(project_id, user.id)
    return result["launch"] | {
        "ready_for_planning": result["ready_for_planning"],
        "missing_conditions": result["missing_conditions"],
        "confirmation_status": result["confirmation_status"],
        "requirements_status": result["requirements_status"],
        "candidate_case_version_id": result["case_version_id"],
        "effective_case_version_id": result["effective_case_version_id"],
    }


@protected.get("/working-roles")
def roles(project_id: str, user: CurrentUser, service: Service) -> dict:
    return service.state(project_id, "roles", user.id)


@protected.get("/working-roles/versions")
def roles_history(project_id: str, service: Service, limit: Limit = 30, offset: Offset = 0) -> list:
    return service.history(project_id, "roles", None, limit, offset)


@protected.get("/working-roles/versions/{version}")
def roles_version(project_id: str, version: int, user: CurrentUser, service: Service) -> dict:
    return service.history(project_id, "roles", version, 1, 0, actor=user.id)


@router.put("/working-roles/draft", dependencies=[Depends(project_membership)])
def roles_draft(project_id: str, user: CurrentUser, body: RolesWrite, service: Service) -> dict:
    return service.save_roles(project_id, user.id, body)


@protected.post("/working-roles/approve")
def approve_roles(
    project_id: str, user: CurrentUser, body: Decision, service: Service, key: Key
) -> dict:
    return service.decide(project_id, "roles", user.id, key, body)


@protected.post("/working-roles/reconfirm")
def reconfirm_roles(
    project_id: str, user: CurrentUser, body: Decision, service: Service, key: Key
) -> dict:
    return service.reconfirm(project_id, user.id, key, body)


@router.post(
    "/working-roles/generate",
    dependencies=[Depends(project_membership)],
    status_code=202,
    response_model=JobView,
    response_model_exclude_unset=True,
    responses=JOB_UNAVAILABLE_RESPONSE,
)
def generate_roles(
    project_id: str, user: CurrentUser, body: Start, service: Jobs, key: Key
) -> dict:
    return service.request(
        project_id, user.id, str(body.case_version_id), key, body.force, "role_suggestion"
    )


@router.post(
    "/working-roles/refine",
    dependencies=[Depends(project_membership)],
    status_code=202,
    response_model=JobView,
    response_model_exclude_unset=True,
    responses=JOB_UNAVAILABLE_RESPONSE,
)
def refine_roles(project_id: str, user: CurrentUser, body: Start, service: Jobs, key: Key) -> dict:
    return service.request(
        project_id, user.id, str(body.case_version_id), key, body.force, "role_refinement"
    )


@protected.get("/concepts")
def concepts(project_id: str, user: CurrentUser, service: Service) -> dict:
    return service.state(project_id, "concepts", user.id)


@router.put("/concepts", dependencies=[Depends(project_membership)])
def write_concepts(
    project_id: str, user: CurrentUser, body: ConceptsWrite, service: Service
) -> dict:
    return service.save_concepts(project_id, user.id, body)


@router.post(
    "/concepts/generate",
    dependencies=[Depends(project_membership)],
    status_code=202,
    response_model=JobView,
    response_model_exclude_unset=True,
    responses=JOB_UNAVAILABLE_RESPONSE,
)
def generate_concepts(
    project_id: str, user: CurrentUser, body: Start, service: Jobs, key: Key
) -> dict:
    return service.request(
        project_id, user.id, str(body.case_version_id), key, body.force, "concept_generation"
    )


@protected.get("/concepts/versions")
def concepts_history(
    project_id: str, service: Service, limit: Limit = 30, offset: Offset = 0
) -> list:
    return service.history(project_id, "concepts", None, limit, offset)


@protected.get("/concepts/versions/{version}")
def concepts_version(project_id: str, version: int, service: Service) -> dict:
    return service.history(project_id, "concepts", version, 1, 0)


@protected.get("/concepts/{concept_id}")
def concept(project_id: str, concept_id: UUID, user: CurrentUser, service: Service) -> dict:
    versions = service.state(project_id, "concepts", user.id)
    for version in (versions["draft"], versions["approved"]):
        if version:
            option = next(
                (o for o in version["data"]["concepts"] if o["id"] == str(concept_id)), None
            )
            if option:
                return option
    raise not_found("Концепция")


@protected.post("/concepts/{concept_id}/select")
def choose_concept(
    project_id: str,
    concept_id: UUID,
    user: CurrentUser,
    body: ConceptDecision,
    service: Service,
    key: Key,
) -> dict:
    return service.decide(project_id, "concepts", user.id, key, body, str(concept_id))


@protected.get("/passport")
def passport(project_id: str, user: CurrentUser, service: Service) -> dict:
    return service.state(project_id, "passport", user.id)


@protected.get("/passport/versions")
def passport_history(
    project_id: str, service: Service, limit: Limit = 30, offset: Offset = 0
) -> list:
    return service.history(project_id, "passport", None, limit, offset)


@protected.get("/passport/versions/{version}")
def passport_version(project_id: str, version: int, service: Service) -> dict:
    return service.history(project_id, "passport", version, 1, 0)


@router.put("/passport/draft", dependencies=[Depends(project_membership)])
def write_passport(
    project_id: str, user: CurrentUser, body: PassportWrite, service: Service
) -> dict:
    return service.save_passport(project_id, user.id, body)


@protected.post("/passport/approve")
def approve_passport(
    project_id: str,
    user: CurrentUser,
    body: Decision,
    service: Service,
    key: Key,
) -> dict:
    return service.decide(project_id, "passport", user.id, key, body)


router.include_router(protected)
