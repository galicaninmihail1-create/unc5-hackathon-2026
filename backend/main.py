"""Run from the repository root: python -m uvicorn backend.main:app --reload."""

import asyncio
import logging
import sqlite3
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_swagger_ui_html, get_swagger_ui_oauth2_redirect_html
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError
from starlette.exceptions import HTTPException

from backend.api.archive_policy import require_project_write_scope
from backend.api.routes import router
from backend.config import Settings
from backend.database.store import Database
from backend.services import hako_proactive
from backend.services.auth import AuthService
from backend.services.cases import CaseService
from backend.services.coach import CoachService
from backend.services.errors import DomainError
from backend.services.governance import GovernanceService
from backend.services.hako_jobs import JobService
from backend.services.hako_proposals import ProposalService
from backend.services.hako_public import UNAVAILABLE, UNAVAILABLE_MESSAGE
from backend.services.launch import LaunchService
from backend.services.lobby import LobbyService
from backend.services.memberships import MembershipService
from backend.services.milestone_verification import MilestoneVerificationService
from backend.services.plan_calendar import utc_now
from backend.services.planning import PlanningService
from backend.services.projects import ProjectService
from backend.services.technical_workspace import TechnicalService
from backend.services.verification import VerificationService

logger = logging.getLogger(__name__)


def create_app(
    settings: Settings | None = None,
    *,
    planning_clock: Callable[[], datetime] = utc_now,
    offline_dialogue: bool = False,
) -> FastAPI:
    settings = settings or Settings.from_env()
    if "*" in settings.cors_origins:
        raise ValueError("CORS_ORIGINS must contain explicit origins for cookie authentication")
    database = Database(settings.database_path)
    projects = ProjectService(database)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        database.initialize()
        stop = asyncio.Event()

        async def finalize_governance():
            while not stop.is_set():
                try:
                    await asyncio.wait_for(stop.wait(), timeout=2)
                except TimeoutError:
                    try:
                        await asyncio.to_thread(app.state.governance.finish_due)
                    except sqlite3.OperationalError:
                        logger.warning("Governance queue database unavailable")

        async def review_once():
            try:
                await asyncio.to_thread(
                    hako_proactive.scan,
                    database,
                    settings,
                    now=int(planning_clock().timestamp()),
                    jobs=app.state.hako_jobs,
                )
            except sqlite3.OperationalError:
                logger.warning("Project deadline review database unavailable")

        async def review_project_deadlines():
            while not stop.is_set():
                try:
                    await asyncio.wait_for(
                        stop.wait(), timeout=settings.hako_review_interval_seconds
                    )
                except TimeoutError:
                    await review_once()

        # Recover missed deadlines before the first snapshot is available to clients.
        await review_once()
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(finalize_governance())
            tasks.create_task(review_project_deadlines())
            try:
                yield
            finally:
                stop.set()

    app = FastAPI(
        title="hakai. — API",
        version="1.0.0",
        lifespan=lifespan,
        dependencies=[Depends(require_project_write_scope)],
        docs_url=None,
        redoc_url=None,
    )
    default_openapi = app.openapi

    def openapi() -> dict:
        if app.openapi_schema is None:
            schema = default_openapi()
            for path in schema["paths"].values():
                for method, operation in path.items():
                    if method not in {"post", "put", "patch", "delete"}:
                        continue
                    for parameter in operation.get("parameters", []):
                        if parameter["in"] == "header" and parameter["name"] == "X-Hakai-CSRF":
                            parameter["required"] = True
                            parameter["schema"] = {"type": "string", "const": "1"}
                            parameter["description"] = "Для записи требуется X-Hakai-CSRF: 1."
            app.openapi_schema = schema
        return app.openapi_schema

    app.openapi = openapi
    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")

    @app.get("/docs", include_in_schema=False)
    def documentation(request: Request) -> HTMLResponse:
        root_path = request.scope.get("root_path", "").rstrip("/")
        return get_swagger_ui_html(
            openapi_url=f"{root_path}/openapi.json",
            title=f"{app.title} — API",
            swagger_js_url=f"{root_path}/static/swagger/swagger-ui-bundle.js",
            swagger_css_url=f"{root_path}/static/swagger/swagger-ui.css",
            swagger_favicon_url="data:,",
            oauth2_redirect_url=f"{root_path}/docs/oauth2-redirect",
        )

    @app.get("/docs/oauth2-redirect", include_in_schema=False)
    def oauth_redirect() -> HTMLResponse:
        return get_swagger_ui_oauth2_redirect_html()

    app.state.auth = AuthService(database)
    app.state.trusted_origins = settings.cors_origins
    app.state.secure_session_cookie = settings.secure_session_cookie
    app.state.projects = projects
    app.state.memberships = MembershipService(database)
    app.state.hako_jobs = JobService(
        database, settings, planning_clock=planning_clock, offline_dialogue=offline_dialogue
    )
    app.state.hako_proposals = ProposalService(app.state.hako_jobs)
    app.state.lobby = LobbyService(database, settings)
    app.state.launch = LaunchService(database)
    app.state.milestone_verification = MilestoneVerificationService(database)
    app.state.technical = TechnicalService(database)
    app.state.verification = VerificationService(database)
    app.state.planning = PlanningService(database, planning_clock, settings=settings)
    app.state.cases = CaseService(database, app.state.hako_jobs)
    app.state.coach = CoachService(projects)
    app.state.governance = GovernanceService(
        database,
        app.state.cases,
        app.state.launch,
        app.state.planning,
        app.state.technical,
        app.state.lobby,
        app.state.milestone_verification,
    )

    @app.exception_handler(DomainError)
    async def domain_error(request: Request, exc: DomainError) -> JSONResponse:
        headers = {"Cache-Control": "no-store"}
        if exc.code in UNAVAILABLE:
            return JSONResponse(
                status_code=503,
                content={"error": {"code": "ai_unavailable", "message": UNAVAILABLE_MESSAGE}},
                headers=headers,
            )
        if exc.status == 429:
            headers["Retry-After"] = str(exc.retry_after)
        return JSONResponse(
            status_code=exc.status,
            content={"error": {"code": exc.code, "message": exc.message}},
            headers=headers,
        )

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": "http_error", "message": str(exc.detail)}},
            headers=exc.headers,
        )

    async def validation_error(request: Request, exc: ValidationError) -> JSONResponse:
        details = [
            {"location": list(error["loc"]), "message": error["msg"], "type": error["type"]}
            for error in exc.errors()
        ]
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "validation_error",
                    "message": "Проверьте введённые данные.",
                    "details": details,
                }
            },
        )

    app.add_exception_handler(RequestValidationError, validation_error)
    app.add_exception_handler(ValidationError, validation_error)

    @app.exception_handler(sqlite3.IntegrityError)
    async def integrity_error(request: Request, exc: sqlite3.IntegrityError) -> JSONResponse:
        return JSONResponse(
            status_code=409,
            content={
                "error": {
                    "code": "data_conflict",
                    "message": "Операция нарушает связи данных проекта.",
                }
            },
        )

    @app.exception_handler(sqlite3.OperationalError)
    async def database_error(request: Request, exc: sqlite3.OperationalError) -> JSONResponse:
        logger.error("SQLite operation failed: %s", type(exc).__name__)
        return JSONResponse(
            status_code=503,
            content={
                "error": {
                    "code": "database_unavailable",
                    "message": "Хранилище временно недоступно.",
                }
            },
        )

    @app.exception_handler(Exception)
    async def unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        logger.error("Unhandled backend error: %s", type(exc).__name__)
        return JSONResponse(
            status_code=500,
            content={
                "error": {
                    "code": "internal_error",
                    "message": "Внутренняя ошибка сервера.",
                }
            },
        )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.cors_origins),
        allow_credentials=True,
        expose_headers=["Retry-After"],
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Content-Type", "X-Hakai-CSRF", "Idempotency-Key"],
    )
    app.include_router(router)
    return app


app = create_app()
