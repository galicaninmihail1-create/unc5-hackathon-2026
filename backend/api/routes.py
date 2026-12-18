"""Thin HTTP routes. Domain rules live in backend.services."""

from functools import cache
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response

from backend.api.auth import (
    CookieToken,
    CurrentUser,
    current_user,
    project_access,
    require_csrf,
    team_chat_access,
)
from backend.api.auth import router as auth_router
from backend.api.cases import router as cases_router
from backend.api.conversations import router as conversations_router
from backend.api.defense import router as defense_router
from backend.api.external_processing import router as processing_router
from backend.api.governance import router as governance_router
from backend.api.guests import router as guest_router
from backend.api.hako import router as hako_router
from backend.api.hako_discussions import router as discussions_router
from backend.api.hako_disputes import router as disputes_router
from backend.api.hako_memory import router as memory_router
from backend.api.hako_packages import router as packages_router
from backend.api.hako_skills import router as skills_router
from backend.api.launch import router as launch_router
from backend.api.lobby import router as lobby_router
from backend.api.memberships import router as membership_router
from backend.api.mentor_feedback import router as mentor_feedback_router
from backend.api.mentor_questions import router as mentor_questions_router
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
    TaskAssignmentWrite,
    TaskCreate,
    TaskStatus,
    TaskUpdate,
)
from backend.api.personal_data import router as personal_data_router
from backend.api.planning import router as planning_router
from backend.api.practice import router as practice_router
from backend.api.results import router as results_router
from backend.api.sync import router as sync_router
from backend.api.technical import router as technical_router
from backend.api.verification import milestones as milestone_router
from backend.api.verification import router as verification_router
from backend.api.work import router as work_router
from backend.api.work_support import router as work_support_router
from backend.services.coach import CoachService
from backend.services.errors import DomainError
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


projects_router = APIRouter(
    dependencies=[Depends(current_user), Depends(require_csrf)],
    responses={
        401: {"model": ErrorResponse, "description": "Необходим вход"},
        403: {"model": ErrorResponse, "description": "Недостаточно прав или ошибка CSRF"},
    },
)
project_router = APIRouter(prefix="/projects/{project_id}", dependencies=[Depends(project_access)])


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


@projects_router.post("/projects", response_model=Project, status_code=201, tags=["projects"])
def create_project(
    body: ProjectCreate, service: Projects, user: CurrentUser, token: CookieToken
) -> dict:
    return service.create_project(body, user.id, token)


@projects_router.post(
    "/personal-projects", response_model=Project, status_code=201, tags=["projects"]
)
def create_personal_project(
    body: ProjectCreate, service: Projects, user: CurrentUser, token: CookieToken
) -> dict:
    return service.create_project(body, user.id, token, own=True)


@projects_router.get("/projects", response_model=list[Project], tags=["projects"])
def list_projects(
    service: Projects,
    user: CurrentUser,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 100,
) -> list[dict]:
    return service.list_projects(user.id, offset, limit)


@project_router.get("", response_model=Project, tags=["projects"])
def get_project(project_id: str, service: Projects) -> dict:
    return service.get_project(project_id)


def can_administer_project(
    project_id: str, service: Projects, user: CurrentUser, token: CookieToken
) -> None:
    service.require_admin(project_id, user.id, token)


@projects_router.patch(
    "/projects/{project_id}",
    response_model=Project,
    tags=["projects"],
    dependencies=[Depends(can_administer_project)],
)
def update_project(
    project_id: str,
    body: ProjectUpdate,
    service: Projects,
    user: CurrentUser,
    token: CookieToken,
) -> dict:
    return service.update_project(project_id, user.id, token, body)


@projects_router.delete("/projects/{project_id}", status_code=204, tags=["projects"])
def delete_project(
    project_id: str, service: Projects, user: CurrentUser, token: CookieToken
) -> Response:
    service.delete_project(project_id, user.id, token)
    return Response(status_code=204)


@project_router.get("/artifacts/{kind}", response_model=Artifact, tags=["artifacts"])
def get_artifact(project_id: str, kind: ArtifactKind, service: Projects) -> dict:
    return service.get_artifact(project_id, kind)


@project_router.put("/artifacts/{kind}", response_model=Artifact, tags=["artifacts"])
def save_artifact(
    project_id: str,
    kind: ArtifactKind,
    body: ArtifactWrite,
    service: Projects,
) -> dict:
    return service.save_artifact(project_id, kind, body)


@project_router.post("/tasks", response_model=Task, status_code=201, tags=["backlog"])
def create_task(project_id: str, body: TaskCreate, service: Projects, user: CurrentUser) -> dict:
    return service.create_task(project_id, body, user.id)


@project_router.get("/tasks", response_model=list[Task], tags=["backlog"])
def list_tasks(
    project_id: str,
    service: Projects,
    status: TaskStatus | None = None,
) -> list[dict]:
    return service.list_tasks(project_id, status)


@project_router.patch("/tasks/{task_id}", response_model=Task, tags=["backlog"])
def update_task(project_id: str, task_id: str, body: TaskUpdate, service: Projects) -> dict:
    return service.update_task(project_id, task_id, body)


@project_router.put("/tasks/{task_id}/assignment", response_model=Task, tags=["backlog"])
def set_task_assignment(
    project_id: str, task_id: str, body: TaskAssignmentWrite, service: Projects, user: CurrentUser
) -> dict:
    return service.set_task_assignment(project_id, task_id, user.id, body)


@project_router.delete("/tasks/{task_id}", status_code=204, tags=["backlog"])
def delete_task(project_id: str, task_id: str, service: Projects) -> Response:
    service.delete_task(project_id, task_id)
    return Response(status_code=204)


@project_router.post(
    "/backlog/from-story-map",
    response_model=BacklogGeneration,
    tags=["backlog"],
)
def generate_backlog(project_id: str, service: Projects) -> dict:
    return service.generate_backlog(project_id)


@project_router.post("/sprints", response_model=Sprint, status_code=201, tags=["sprints"])
def create_sprint(project_id: str, body: SprintCreate, service: Projects) -> dict:
    return service.create_sprint(project_id, body)


@project_router.get("/sprints", response_model=list[Sprint], tags=["sprints"])
def list_sprints(project_id: str, service: Projects) -> list[dict]:
    return service.list_sprints(project_id)


@project_router.put("/sprints/{sprint_id}", response_model=Sprint, tags=["sprints"])
def update_sprint(project_id: str, sprint_id: str, body: SprintCreate, service: Projects) -> dict:
    return service.update_sprint(project_id, sprint_id, body)


@project_router.patch(
    "/sprints/{sprint_id}/status",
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


@project_router.post(
    "/ceremonies/{kind}",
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


@project_router.get(
    "/ceremonies/{kind}",
    response_model=list[Ceremony],
    tags=["ceremonies"],
)
def list_ceremonies(project_id: str, kind: CeremonyKind, service: Projects) -> list[dict]:
    return service.list_ceremonies(project_id, kind)


@project_router.put(
    "/ceremonies/{kind}/{ceremony_id}",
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


@project_router.get("/progress", response_model=Progress, tags=["progress"])
def progress(project_id: str, service: Projects) -> dict:
    return service.progress(project_id)


@project_router.post(
    "/coach",
    status_code=503,
    response_model=ErrorResponse,
    tags=["coach"],
)
def coach(project_id: str, body: CoachRequest) -> None:
    raise DomainError("legacy_coach_disabled", "Синхронный наставник отключён.", 503)


@project_router.get(
    "/coach",
    response_model=list[CoachReply],
    tags=["coach"],
    dependencies=[Depends(team_chat_access)],
)
def coach_history(project_id: str, service: Coach) -> list[dict]:
    return service.history(project_id)


projects_router.include_router(project_router)
router.include_router(projects_router)
router.include_router(auth_router)
router.include_router(guest_router)
router.include_router(membership_router)
router.include_router(lobby_router)
router.include_router(cases_router)
router.include_router(hako_router)
router.include_router(launch_router)
router.include_router(governance_router)
router.include_router(processing_router)
planning_router.include_router(results_router)
router.include_router(planning_router)

router.include_router(verification_router)
router.include_router(milestone_router)
router.include_router(technical_router)
router.include_router(work_router)
router.include_router(sync_router)

router.include_router(conversations_router)
router.include_router(discussions_router)
router.include_router(disputes_router)
router.include_router(memory_router)
router.include_router(packages_router)
router.include_router(skills_router)
router.include_router(practice_router)
router.include_router(mentor_questions_router)
router.include_router(mentor_feedback_router)
router.include_router(work_support_router)
router.include_router(defense_router)
router.include_router(personal_data_router)
