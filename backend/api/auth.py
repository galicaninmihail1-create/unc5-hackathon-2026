"""Cookie sessions and project authorization dependencies."""

from collections.abc import AsyncIterator
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Request, Response
from fastapi.security import APIKeyCookie
from pydantic import Field, SecretStr, StringConstraints
from starlette.concurrency import run_in_threadpool

from backend.api.models import ErrorResponse, ExplicitConfirmation, Model, Title
from backend.database.store import project_scope
from backend.services.auth import (
    SESSION_SECONDS,
    AuthService,
    ProjectRole,
    Session,
    User,
    forbidden,
)
from backend.services.errors import DomainError

COOKIE = "__Host-hakai_session"
DEV_COOKIE = "hakai_session"
CSRF_HEADER = "X-Hakai-CSRF"

Username = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_]{3,32}$")]
LoginPassword = Annotated[SecretStr, Field(min_length=1, max_length=128)]
RegistrationPassword = Annotated[SecretStr, Field(min_length=15, max_length=128)]


class Login(Model):
    username: Username
    password: LoginPassword


class Registration(Login):
    password: RegistrationPassword
    display_name: Title


class UserResponse(Model):
    id: str
    username: str
    display_name: str


def auth_service(request: Request) -> AuthService:
    return request.app.state.auth


def _cookie_name(request: Request) -> str:
    return COOKIE if request.app.state.secure_session_cookie else DEV_COOKIE


class SessionCookie(APIKeyCookie):
    async def __call__(self, request: Request) -> str | None:
        return request.cookies.get(_cookie_name(request))


Auth = Annotated[AuthService, Depends(auth_service)]
CookieToken = Annotated[str | None, Depends(SessionCookie(name=COOKIE, auto_error=False))]


def current_user(auth: Auth, token: CookieToken, response: Response) -> User:
    user = auth.current_user(token)
    response.headers["Cache-Control"] = "no-store"
    return user


CurrentUser = Annotated[User, Depends(current_user)]


def require_csrf(
    request: Request,
    marker: Annotated[str | None, Header(alias=CSRF_HEADER)] = None,
) -> None:
    if request.method in {"GET", "HEAD", "OPTIONS"}:
        return
    origin = request.headers.get("origin")
    if marker != "1" or (origin is not None and origin not in request.app.state.trusted_origins):
        raise DomainError("csrf_rejected", "Запрос не прошёл проверку CSRF.", 403)


async def project_membership(
    project_id: str, user: CurrentUser, auth: Auth
) -> AsyncIterator[ProjectRole]:
    role = await run_in_threadpool(auth.project_role, user.id, project_id)
    scope = project_scope.set((project_id, user.id, role))
    try:
        yield role
    finally:
        project_scope.reset(scope)


def project_access(
    request: Request, role: Annotated[ProjectRole, Depends(project_membership)]
) -> ProjectRole:
    if request.method not in {"GET", "HEAD"} and role != ProjectRole.TEAMLEAD:
        raise forbidden()
    return role


def team_chat_access(role: Annotated[ProjectRole, Depends(project_access)]) -> None:
    if role == ProjectRole.MENTOR:
        raise forbidden()


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _set_session(request: Request, response: Response, session: Session) -> User:
    response.headers["Cache-Control"] = "no-store"
    response.set_cookie(
        _cookie_name(request),
        session.token,
        max_age=SESSION_SECONDS,
        httponly=True,
        secure=request.app.state.secure_session_cookie,
        samesite="lax",
        path="/",
    )
    return session.user


router = APIRouter(
    prefix="/auth",
    tags=["auth"],
    dependencies=[Depends(require_csrf)],
    responses={403: {"model": ErrorResponse, "description": "Ошибка CSRF"}},
)
too_many_attempts = {"model": ErrorResponse, "description": "Слишком много попыток"}
unauthorized = {"model": ErrorResponse, "description": "Необходим вход или неверные данные"}


@router.post(
    "/register",
    response_model=UserResponse,
    status_code=201,
    responses={429: too_many_attempts},
)
def register(body: Registration, request: Request, response: Response, auth: Auth) -> User:
    session = auth.register(
        body.username.lower(),
        body.display_name,
        body.password.get_secret_value(),
        _client_ip(request),
        request.cookies.get(_cookie_name(request)),
    )
    return _set_session(request, response, session)


@router.post(
    "/login", response_model=UserResponse, responses={401: unauthorized, 429: too_many_attempts}
)
def login(body: Login, request: Request, response: Response, auth: Auth) -> User:
    session = auth.login(
        body.username.lower(),
        body.password.get_secret_value(),
        _client_ip(request),
        request.cookies.get(_cookie_name(request)),
    )
    return _set_session(request, response, session)


def _clear_session_cookie(request: Request, response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"
    response.delete_cookie(
        _cookie_name(request),
        path="/",
        httponly=True,
        secure=request.app.state.secure_session_cookie,
        samesite="lax",
    )


@router.post("/logout", status_code=204)
def logout(request: Request, response: Response, auth: Auth) -> None:
    auth.logout(request.cookies.get(_cookie_name(request)))
    _clear_session_cookie(request, response)


@router.get("/me", response_model=UserResponse, responses={401: unauthorized})
def me(user: CurrentUser) -> User:
    return user


class AccountDeletion(Model):
    password: LoginPassword
    confirm_deletion: ExplicitConfirmation


class AccountDeletionImpact(Model):
    project_id: UUID
    transfer_ownership: bool
    transfer_lead: bool


@router.get(
    "/me/deletion-impact", response_model=list[AccountDeletionImpact], responses={401: unauthorized}
)
def deletion_impact(user: CurrentUser, token: CookieToken, auth: Auth) -> list[dict]:
    return auth.deletion_impact(user.id, token)


@router.delete("/account", status_code=204, responses={401: unauthorized, 429: too_many_attempts})
def delete_account(
    body: AccountDeletion,
    request: Request,
    response: Response,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
) -> None:
    auth.delete_account(user.id, token, body.password.get_secret_value())
    _clear_session_cookie(request, response)
