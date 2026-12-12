"""Informed opt-in, refusal and withdrawal of external processor consent."""

from uuid import UUID

from fastapi import APIRouter, Depends

from backend.api.auth import Auth, CookieToken, CurrentUser, require_csrf
from backend.api.external_processing_models import (
    ExternalConsentView,
    ExternalConsentWrite,
    ExternalPolicyDescription,
)
from backend.api.hako import Key
from backend.api.planning import ERRORS, require_project_member
from backend.services import external_processing as processing

router = APIRouter(
    prefix="/projects/{project_id}/external-processing",
    dependencies=[Depends(require_project_member), Depends(require_csrf)],
    responses=ERRORS,
    tags=["external-processing"],
)


@router.get("/policy", response_model=ExternalPolicyDescription)
def policy(project_id: UUID):
    return {"policy_version": processing.CURRENT_POLICY, "information": processing.NOTICE}


@router.get("/project", response_model=ExternalConsentView)
def project_consent(project_id: UUID, user: CurrentUser, token: CookieToken, auth: Auth):
    with auth.database.transaction() as repo:
        return processing.project_view(repo.connection, str(project_id), user.id, token)


@router.post("/project/revocation", response_model=ExternalConsentView)
def revoke_project(
    project_id: UUID,
    body: ExternalConsentWrite,
    key: Key,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
):
    with auth.database.transaction(write=True) as repo:
        return processing.revoke_project(
            repo.connection, str(project_id), user.id, token, key, body
        )


@router.get("/consent", response_model=ExternalConsentView)
def consent(
    project_id: UUID,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
    case_version_id: UUID | None = None,
):
    with auth.database.transaction() as repo:
        return processing.view(
            repo.connection,
            str(project_id),
            user.id,
            token,
            str(case_version_id) if case_version_id else None,
        )


@router.post("/consent", response_model=ExternalConsentView)
def consent_change(
    project_id: UUID,
    body: ExternalConsentWrite,
    key: Key,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
    case_version_id: UUID | None = None,
):
    with auth.database.transaction(write=True) as repo:
        return processing.change(
            repo.connection,
            str(project_id),
            user.id,
            token,
            key,
            body,
            str(case_version_id) if case_version_id else None,
        )


@router.get("/dialogue/policy")
def dialogue_policy(project_id: UUID):
    return {
        "provider": "gigachat",
        "policy_version": processing.CURRENT_POLICY,
        "processing_enabled": False,
        "information": processing.DIALOGUE_NOTICE,
        "categories": ["ordinary_project", "personal"],
    }


@router.get("/dialogue/project", response_model=ExternalConsentView)
def dialogue_project(project_id: UUID, user: CurrentUser, token: CookieToken, auth: Auth):
    with auth.database.transaction() as repo:
        return processing.project_view(
            repo.connection, str(project_id), user.id, token, dialogue=True
        )


@router.post("/dialogue/project/revocation", response_model=ExternalConsentView)
def revoke_dialogue_project(
    project_id: UUID,
    body: ExternalConsentWrite,
    key: Key,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
):
    with auth.database.transaction(write=True) as repo:
        return processing.revoke_project(
            repo.connection, str(project_id), user.id, token, key, body, dialogue=True
        )


@router.get("/dialogue/consent", response_model=ExternalConsentView)
def dialogue_consent(
    project_id: UUID,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
    message_id: UUID | None = None,
):
    with auth.database.transaction() as repo:
        return processing.dialogue_consent(
            repo.connection,
            str(project_id),
            user.id,
            token,
            str(message_id) if message_id else None,
        )


@router.post("/dialogue/consent", response_model=ExternalConsentView)
def change_dialogue_consent(
    project_id: UUID,
    body: ExternalConsentWrite,
    key: Key,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
    message_id: UUID | None = None,
):
    with auth.database.transaction(write=True) as repo:
        return processing.dialogue_consent(
            repo.connection,
            str(project_id),
            user.id,
            token,
            str(message_id) if message_id else None,
            key=key,
            body=body,
        )
