"""Invitation entry and recovery over the ordinary cookie session."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from pydantic import Field, SecretStr

from backend.api.auth import (
    Auth,
    CookieToken,
    CurrentUser,
    RegistrationPassword,
    Username,
    _clear_session_cookie,
    _client_ip,
    _set_session,
    require_csrf,
    too_many_attempts,
    unauthorized,
)
from backend.api.models import ErrorResponse, ExplicitConfirmation, Model, Title
from backend.database.guests import is_guest
from backend.services import guests, sync_feed

router = APIRouter(
    prefix="/auth/guest",
    tags=["auth"],
    dependencies=[Depends(require_csrf)],
    responses={
        401: unauthorized,
        403: {"model": ErrorResponse, "description": "Ошибка CSRF или доступа"},
        404: {"model": ErrorResponse, "description": "Приглашение или восстановление недоступно"},
        409: {"model": ErrorResponse, "description": "Сессия или имя пользователя уже заняты"},
        429: too_many_attempts,
    },
)


class GuestEntry(Model):
    invitation_token: Annotated[SecretStr, Field(min_length=1, max_length=128)]
    display_name: Title


class GuestProof(Model):
    recovery_secret: Annotated[SecretStr, Field(min_length=1, max_length=128)]


class GuestUpgrade(GuestProof):
    username: Username
    password: RegistrationPassword
    explicit_consent: ExplicitConfirmation


class GuestDeletion(GuestProof):
    confirm_deletion: ExplicitConfirmation


class GuestRecovery(Model):
    id: UUID
    display_name: str
    recovery_secret: str


class GuestJoined(GuestRecovery):
    project_id: UUID
    membership_id: UUID
    state: Literal["pending"]


class GuestStatus(Model):
    guest: bool


@router.get("", response_model=GuestStatus)
def guest_status(user: CurrentUser, token: CookieToken, auth: Auth) -> dict:
    with auth.database.transaction() as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        return {"guest": is_guest(repo.connection, user.id)}


@router.post("", response_model=GuestJoined, status_code=201)
def join(body: GuestEntry, request: Request, response: Response, token: CookieToken, auth: Auth):
    session, secret, membership = guests.join(
        auth,
        body.invitation_token.get_secret_value(),
        body.display_name,
        _client_ip(request),
        token,
    )
    user = _set_session(request, response, session)
    return {
        "id": user.id,
        "display_name": user.display_name,
        "recovery_secret": secret,
        "project_id": membership["project_id"],
        "membership_id": membership["id"],
        "state": membership["state"],
    }


@router.post("/recover", response_model=GuestRecovery)
def recover(body: GuestProof, request: Request, response: Response, token: CookieToken, auth: Auth):
    session, secret = guests.recover(
        auth, body.recovery_secret.get_secret_value(), _client_ip(request), token
    )
    user = _set_session(request, response, session)
    return {"id": user.id, "display_name": user.display_name, "recovery_secret": secret}


@router.post("/register", response_model=GuestStatus)
def register(
    body: GuestUpgrade,
    request: Request,
    response: Response,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
):
    session = guests.register(
        auth,
        user.id,
        token,
        body.recovery_secret.get_secret_value(),
        body.username.lower(),
        body.password.get_secret_value(),
    )
    _set_session(request, response, session)
    return {"guest": False}


@router.post("/revoke-sessions", status_code=204)
def revoke_sessions(
    body: GuestProof,
    request: Request,
    response: Response,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
) -> None:
    guests.revoke(auth, user.id, token, body.recovery_secret.get_secret_value(), delete=False)
    _clear_session_cookie(request, response)


@router.delete("", status_code=204)
def delete(
    body: GuestDeletion,
    request: Request,
    response: Response,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
) -> None:
    guests.revoke(auth, user.id, token, body.recovery_secret.get_secret_value(), delete=True)
    _clear_session_cookie(request, response)
