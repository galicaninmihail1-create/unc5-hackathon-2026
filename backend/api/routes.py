"""Thin HTTP routes. Domain rules live in backend.services."""

from functools import cache
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response

from backend.api.models import (
    Artifact,
    ArtifactKind,
    ArtifactWrite,
    BacklogGeneration,
    Ceremony,
    CeremonyKind,
    CeremonyWrite,
    CoachReply,
    CoachRequest,
    ErrorResponse,
    Progress,
    Project,
    ProjectCreate,
    ProjectUpdate,
    Sprint,
    SprintCreate,
    SprintTransition,
    Task,
    TaskCreate,
    TaskStatus,
    TaskUpdate,
)
from backend.services.coach import CoachService
from backend.services.projects import ProjectService

router = APIRouter(
    prefix="/api/v1",
    responses={
        code: {"model": ErrorResponse, "description": description}
        for code, description in {
            404: "Ресурс не найден",
            409: "Конфликт данных или состояния",
            422: "Некорректные данные",
            500: "Внутренняя ошибка сервера",
            503: "Сервис временно недоступен",
        }.items()
    },
)


def project_service(request: Request) -> ProjectService:
    return request.app.state.projects


def coach_service(request: Request) -> CoachService:
    return request.app.state.coach


Projects = Annotated[ProjectService, Depends(project_service)]
Coach = Annotated[CoachService, Depends(coach_service)]


@router.get("/health", tags=["system"])
def health(service: Projects) -> dict:
    with service.database.transaction() as repo:
        repo.connection.execute("SELECT 1 FROM projects LIMIT 1").fetchone()
    return {"status": "ok"}


@router.get("/schemas", tags=["system"])
@cache
def schemas() -> dict:
    """JSON schemas of the dynamic data fields, for frontend forms and AI adapters."""
    from backend.api.models import ARTIFACT_MODELS, CEREMONY_MODELS

    return {
        "artifacts": {kind: model.model_json_schema() for kind, model in ARTIFACT_MODELS.items()},
        "ceremonies": {kind: model.model_json_schema() for kind, model in CEREMONY_MODELS.items()},
    }


@router.post("/projects", response_model=Project, status_code=201, tags=["projects"])
def create_project(body: ProjectCreate, service: Projects) -> dict:
    return service.create_project(body)


@router.get("/projects", response_model=list[Project], tags=["projects"])
def list_projects(
    service: Projects,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 100,
) -> list[dict]:
    return service.list_projects(offset, limit)


@router.get("/projects/{project_id}", response_model=Project, tags=["projects"])
def get_project(project_id: str, service: Projects) -> dict:
    return service.get_project(project_id)


@router.patch("/projects/{project_id}", response_model=Project, tags=["projects"])
def update_project(project_id: str, body: ProjectUpdate, service: Projects) -> dict:
    return service.update_project(project_id, body)


@router.delete("/projects/{project_id}", status_code=204, tags=["projects"])
def delete_project(project_id: str, service: Projects) -> Response:
    service.delete_project(project_id)
    return Response(status_code=204)


@router.get("/projects/{project_id}/artifacts/{kind}", response_model=Artifact, tags=["artifacts"])
def get_artifact(project_id: str, kind: ArtifactKind, service: Projects) -> dict:
    return service.get_artifact(project_id, kind)


@router.put("/projects/{project_id}/artifacts/{kind}", response_model=Artifact, tags=["artifacts"])
def save_artifact(
    project_id: str,
    kind: ArtifactKind,
    body: ArtifactWrite,
    service: Projects,
) -> dict:
    return service.save_artifact(project_id, kind, body)


@router.post("/projects/{project_id}/tasks", response_model=Task, status_code=201, tags=["backlog"])
def create_task(project_id: str, body: TaskCreate, service: Projects) -> dict:
    return service.create_task(project_id, body)


@router.get("/projects/{project_id}/tasks", response_model=list[Task], tags=["backlog"])
def list_tasks(
    project_id: str,
    service: Projects,
    status: TaskStatus | None = None,
) -> list[dict]:
    return service.list_tasks(project_id, status)


@router.patch("/projects/{project_id}/tasks/{task_id}", response_model=Task, tags=["backlog"])
def update_task(project_id: str, task_id: str, body: TaskUpdate, service: Projects) -> dict:
    return service.update_task(project_id, task_id, body)


@router.delete("/projects/{project_id}/tasks/{task_id}", status_code=204, tags=["backlog"])
def delete_task(project_id: str, task_id: str, service: Projects) -> Response:
    service.delete_task(project_id, task_id)
    return Response(status_code=204)


@router.post(
    "/projects/{project_id}/backlog/from-story-map",
    response_model=BacklogGeneration,
    tags=["backlog"],
)
def generate_backlog(project_id: str, service: Projects) -> dict:
    return service.generate_backlog(project_id)


@router.post(
    "/projects/{project_id}/sprints", response_model=Sprint, status_code=201, tags=["sprints"]
)
def create_sprint(project_id: str, body: SprintCreate, service: Projects) -> dict:
    return service.create_sprint(project_id, body)


@router.get("/projects/{project_id}/sprints", response_model=list[Sprint], tags=["sprints"])
def list_sprints(project_id: str, service: Projects) -> list[dict]:
    return service.list_sprints(project_id)


@router.put("/projects/{project_id}/sprints/{sprint_id}", response_model=Sprint, tags=["sprints"])
def update_sprint(project_id: str, sprint_id: str, body: SprintCreate, service: Projects) -> dict:
    return service.update_sprint(project_id, sprint_id, body)


@router.patch(
    "/projects/{project_id}/sprints/{sprint_id}/status",
    response_model=Sprint,
    tags=["sprints"],
)
def transition_sprint(
    project_id: str,
    sprint_id: str,
    body: SprintTransition,
    service: Projects,
) -> dict:
    return service.transition_sprint(project_id, sprint_id, body.status)


@router.post(
    "/projects/{project_id}/ceremonies/{kind}",
    response_model=Ceremony,
    status_code=201,
    tags=["ceremonies"],
)
def create_ceremony(
    project_id: str,
    kind: CeremonyKind,
    body: CeremonyWrite,
    service: Projects,
) -> dict:
    return service.save_ceremony(project_id, kind, body)


@router.get(
    "/projects/{project_id}/ceremonies/{kind}",
    response_model=list[Ceremony],
    tags=["ceremonies"],
)
def list_ceremonies(project_id: str, kind: CeremonyKind, service: Projects) -> list[dict]:
    return service.list_ceremonies(project_id, kind)


@router.put(
    "/projects/{project_id}/ceremonies/{kind}/{ceremony_id}",
    response_model=Ceremony,
    tags=["ceremonies"],
)
def update_ceremony(
    project_id: str,
    kind: CeremonyKind,
    ceremony_id: str,
    body: CeremonyWrite,
    service: Projects,
) -> dict:
    return service.save_ceremony(project_id, kind, body, ceremony_id)


@router.get("/projects/{project_id}/progress", response_model=Progress, tags=["progress"])
def progress(project_id: str, service: Projects) -> dict:
    return service.progress(project_id)


@router.post(
    "/projects/{project_id}/coach",
    response_model=CoachReply,
    tags=["coach"],
    responses={
        code: {"model": ErrorResponse, "description": description}
        for code, description in {
            413: "Слишком большой контекст",
            429: "Лимит ИИ-сервиса",
            502: "Некорректный ответ ИИ",
            504: "Таймаут ИИ-сервиса",
        }.items()
    },
)
async def coach(project_id: str, body: CoachRequest, service: Coach) -> dict:
    return await service.advise(project_id, body)


@router.get("/projects/{project_id}/coach", response_model=list[CoachReply], tags=["coach"])
def coach_history(project_id: str, service: Coach) -> list[dict]:
    return service.history(project_id)
