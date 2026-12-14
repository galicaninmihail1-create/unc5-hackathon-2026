"""Authenticated planning routes and safe starting of working tasks."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Request, Response
from pydantic import Field

from backend.api.auth import (
    Auth,
    CookieToken,
    CurrentUser,
    project_access,
    project_membership,
    require_csrf,
)
from backend.api.execution_models import (
    ActionAvailability,
    BlockerWrite,
    ProblemEpisode,
    ProblemObservation,
    ResolveBlocker,
    TaskBlocker,
    TaskHistoryEntry,
    TransitionWrite,
    WorkObstacleWrite,
)
from backend.api.hako import JOB_UNAVAILABLE_RESPONSE, Jobs, JobView, Key, Limit, Offset, Start
from backend.api.lobby_models import LobbyModel
from backend.api.models import ErrorResponse
from backend.api.plan_models import ApprovePlan, DraftWrite, ExpectedVersion, PlannedTask
from backend.api.plan_responses import (
    GraphView,
    PlanSnapshot,
    PlanValidation,
    PlanVersion,
    PlanVersionDetail,
    PlanVersionSummary,
    WorkloadView,
)
from backend.services.planning import PlanningService

ERRORS = {
    code: {"model": ErrorResponse, "description": description}
    for code, description in {
        401: "Требуется сессия",
        403: "Недостаточно полномочий или отклонён CSRF",
        404: "Проект или объект недоступен",
        409: "Конфликт версий, решений или состояния",
        422: "Некорректный запрос или решение",
        503: "Временно недоступна база данных",
    }.items()
}

router = APIRouter(
    prefix="/projects/{project_id}",
    dependencies=[Depends(require_csrf)],
    tags=["planning"],
    responses=ERRORS,
)
plan = APIRouter(prefix="/plan", dependencies=[Depends(project_access)])


def planning_service(request: Request) -> PlanningService:
    return request.app.state.planning


Planning = Annotated[PlanningService, Depends(planning_service)]


@plan.get("", response_model=PlanSnapshot, response_model_exclude_unset=True)
def get_plan(project_id: str, service: Planning, jobs: Jobs, user: CurrentUser) -> dict:
    return service.state(project_id, jobs.settings, user.id)


@router.put(
    "/plan/draft",
    dependencies=[Depends(project_membership)],
    response_model=PlanVersion,
    response_model_exclude_unset=True,
)
def save_plan(project_id: str, service: Planning, user: CurrentUser, body: DraftWrite) -> dict:
    return service.save(project_id, user.id, body)


@router.post(
    "/plan/generate",
    dependencies=[Depends(project_membership)],
    status_code=202,
    response_model=JobView,
    response_model_exclude_unset=True,
    responses=JOB_UNAVAILABLE_RESPONSE,
)
def generate_plan(project_id: str, service: Jobs, user: CurrentUser, body: Start, key: Key) -> dict:
    return service.request(
        project_id, user.id, str(body.case_version_id), key, body.force, "plan_generation"
    )


@router.post(
    "/plan/validate",
    dependencies=[Depends(project_membership)],
    response_model=PlanValidation,
    response_model_exclude_unset=True,
)
def validate_plan(
    project_id: str, service: Planning, user: CurrentUser, body: ExpectedVersion
) -> dict:
    return service.validate(project_id, user.id, body.expected_version)


@plan.post("/approve", response_model=PlanVersion, response_model_exclude_unset=True)
def approve_plan(
    project_id: str, service: Planning, user: CurrentUser, body: ApprovePlan, key: Key
) -> dict:
    return service.approve(project_id, user.id, key, body)


@plan.get("/versions", response_model=list[PlanVersionSummary], response_model_exclude_unset=True)
def list_versions(
    project_id: str, service: Planning, limit: Limit = 30, offset: Offset = 0
) -> list[dict]:
    return service.versions(project_id, limit, offset)


@plan.get(
    "/versions/{version_id}", response_model=PlanVersionDetail, response_model_exclude_unset=True
)
def get_version(
    project_id: str, version_id: UUID, service: Planning, compare_to: UUID | None = None
) -> dict:
    return service.version(project_id, str(version_id), str(compare_to) if compare_to else None)


@plan.get("/graph", response_model=GraphView, response_model_exclude_unset=True)
def graph(project_id: str, service: Planning, jobs: Jobs) -> dict:
    return get_diagnostic(project_id, service, jobs, "graph")


@plan.get("/workload", response_model=WorkloadView, response_model_exclude_unset=True)
def workload(project_id: str, service: Planning, jobs: Jobs) -> dict:
    return get_diagnostic(project_id, service, jobs, "workload")


def get_diagnostic(project: str, service: Planning, jobs: Jobs, field: str) -> dict:
    state = service.state(project, jobs.settings)
    version = state["approved"] or state["draft"]
    report = state["validation"]
    diagnostic = {
        "version_id": version["id"] if version else None,
        "needs_review": state["needs_review"],
        field: report[field] if report else None,
        "schedule_feasible": report["schedule_feasible"] if report else None,
    }
    if field == "graph" and report and "calendar" in report:
        diagnostic["calendar"] = report["calendar"]
    return diagnostic


def require_project_member(project_id: str, user: CurrentUser, auth: Auth) -> None:
    auth.project_role(user.id, project_id)


class MentorSummaryItem(LobbyModel):
    task_id: UUID
    title: str
    expected_result: str
    status: str
    version: int


class MentorSummarySource(LobbyModel):
    task_id: UUID
    version: int
    criterion_ids: list[UUID]


class ReviewDirection(LobbyModel):
    total: int
    confirmed: int
    blocked: int


class ReviewWork(LobbyModel):
    task_id: UUID
    version: int
    title: str
    direction: str
    status: str
    priority: str
    deadline: str | None
    confirmed: bool
    result_version: int | None
    risks: list[str]
    blockers: list[str]
    help_needed: str | None


class ReviewRequirement(LobbyModel):
    requirement_id: UUID
    description: str
    mandatory: bool
    state: str
    version: int


class MentorOverview(LobbyModel):
    basis: str
    revision: int
    prepared_at: int
    reason: Literal["requested", "changed", "critical", "scheduled"]
    state: Literal["facts", "queued", "running", "available", "unavailable"]
    work: list[ReviewWork]
    directions: dict[str, ReviewDirection]
    confirmed_tasks: int
    requirements: list[ReviewRequirement] | None
    confirmed_requirements: int | None
    decision_versions: dict[str, int]
    deadlines: dict[str, str]
    remaining_seconds: dict[str, int]
    advice: str | None
    generated_at: int | None


class MentorOverviewRequest(LobbyModel):
    task_id: UUID | None = None
    expected_basis: str = Field(pattern=r"^[a-f0-9]{64}$")


class ScopedMentorSummary(LobbyModel):
    scope: Literal["task", "team"]
    items: list[MentorSummaryItem]
    source_refs: list[MentorSummarySource]
    allowed_actions: list[str]
    overview: MentorOverview | None = None


@router.get(
    "/mentor/summary",
    response_model=ScopedMentorSummary,
    dependencies=[Depends(require_project_member)],
)
def mentor_summary(
    project_id: str,
    service: Planning,
    user: CurrentUser,
    token: CookieToken,
    response: Response,
    task_id: UUID | None = None,
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return service.mentor_summary(project_id, user.id, str(task_id) if task_id else None, token)


@router.post(
    "/mentor/summary",
    response_model=ScopedMentorSummary,
    dependencies=[Depends(require_project_member)],
)
def request_mentor_summary(
    project_id: str,
    service: Planning,
    jobs: Jobs,
    user: CurrentUser,
    token: CookieToken,
    key: Key,
    body: MentorOverviewRequest,
    response: Response,
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return service.mentor_summary(
        project_id,
        user.id,
        str(body.task_id) if body.task_id else None,
        token,
        jobs=jobs,
        expected_basis=body.expected_basis,
        key=key,
    )


@router.get(
    "/tasks/me",
    response_model=list[PlannedTask],
    response_model_exclude_unset=True,
    dependencies=[Depends(require_project_member)],
)
def my_tasks(project_id: str, service: Planning, user: CurrentUser) -> list[dict]:
    return service.my_tasks(project_id, user.id)


class TaskDetail(PlannedTask):
    actions: dict[str, ActionAvailability]


execution = APIRouter(
    prefix="/plan/tasks/{task_id}", dependencies=[Depends(require_project_member)]
)
OptionalKey = Annotated[
    str | None, Header(alias="Idempotency-Key", pattern=r"^[A-Za-z0-9._:-]{1,100}$")
]


@execution.get("", response_model=TaskDetail, response_model_exclude_unset=True)
def get_task(project_id: str, task_id: UUID, service: Planning, user: CurrentUser) -> dict:
    return service.task(project_id, user.id, str(task_id))


@execution.post("/start", response_model=PlannedTask, response_model_exclude_unset=True)
def start_task(
    project_id: str,
    task_id: UUID,
    service: Planning,
    user: CurrentUser,
    body: ExpectedVersion,
    token: CookieToken,
    key: OptionalKey = None,
) -> dict:
    command = TransitionWrite(expected_version=body.expected_version, action="start")
    return service.change_task(project_id, user.id, str(task_id), command, key, token)


@execution.post("/transitions", response_model=PlannedTask, response_model_exclude_unset=True)
def change_task(
    project_id: str,
    task_id: UUID,
    service: Planning,
    user: CurrentUser,
    body: TransitionWrite,
    key: Key,
    token: CookieToken,
) -> dict:
    return service.change_task(project_id, user.id, str(task_id), body, key, token)


@execution.get("/blockers", response_model=list[TaskBlocker], response_model_exclude_unset=True)
def list_blockers(project_id: str, task_id: UUID, service: Planning, user: CurrentUser) -> list:
    return service.blockers(project_id, user.id, str(task_id))


@execution.post("/blockers", response_model=PlannedTask, response_model_exclude_unset=True)
def add_blocker(
    project_id: str,
    task_id: UUID,
    service: Planning,
    user: CurrentUser,
    body: BlockerWrite,
    key: Key,
    token: CookieToken,
) -> dict:
    return service.change_task(project_id, user.id, str(task_id), body, key, token)


@execution.post(
    "/blockers/identified", response_model=PlannedTask, response_model_exclude_unset=True
)
def add_identified_blocker(
    project_id: str,
    task_id: UUID,
    service: Planning,
    user: CurrentUser,
    body: WorkObstacleWrite,
    key: Key,
    token: CookieToken,
) -> dict:
    return service.change_task(project_id, user.id, str(task_id), body, key, token)


@execution.get("/blockers/{blocker_id}/episode", response_model=ProblemEpisode)
def problem_episode(
    project_id: str, task_id: UUID, blocker_id: UUID, service: Planning, user: CurrentUser
) -> dict:
    return service.problem_episode(project_id, user.id, str(task_id), str(blocker_id))


@execution.post(
    "/blockers/{blocker_id}/observations",
    response_model=PlannedTask,
    response_model_exclude_unset=True,
)
def observe_problem(
    project_id: str,
    task_id: UUID,
    blocker_id: UUID,
    service: Planning,
    user: CurrentUser,
    body: ProblemObservation,
    key: Key,
    token: CookieToken,
) -> dict:
    return service.change_task(
        project_id, user.id, str(task_id), body, key, token, blocker_id=str(blocker_id)
    )


@execution.post(
    "/blockers/{blocker_id}/resolve", response_model=PlannedTask, response_model_exclude_unset=True
)
def resolve_blocker(
    project_id: str,
    task_id: UUID,
    blocker_id: UUID,
    service: Planning,
    user: CurrentUser,
    body: ResolveBlocker,
    key: Key,
    token: CookieToken,
) -> dict:
    return service.change_task(
        project_id, user.id, str(task_id), body, key, token, blocker_id=str(blocker_id)
    )


@execution.get("/history", response_model=list[TaskHistoryEntry], response_model_exclude_unset=True)
def task_history(
    project_id: str,
    task_id: UUID,
    service: Planning,
    user: CurrentUser,
    limit: Limit = 30,
    offset: Offset = 0,
) -> list:
    return service.history(project_id, user.id, str(task_id), limit, offset)


router.include_router(plan)
router.include_router(execution)
