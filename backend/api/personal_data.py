"""Explicit profile exports and selective cross-project transfer."""

from datetime import datetime
from time import time
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from pydantic import Field, model_validator

from backend.api.auth import Auth, CookieToken, CurrentUser, require_csrf
from backend.api.hako import Key
from backend.api.launch import Lobby
from backend.api.lobby_models import LobbyModel, Version
from backend.api.planning import ERRORS, require_project_member
from backend.services import personal_data, sync_feed

router = APIRouter(
    prefix="/projects/{project_id}/data",
    dependencies=[Depends(require_project_member), Depends(require_csrf)],
    responses=ERRORS,
    tags=["data"],
)
ProfileField = Literal[
    "programming_languages",
    "development_tools",
    "design_tools",
    "preferred_directions",
    "learning_goals",
    "technical_level",
    "ai_experience",
    "hackathon_experience",
    "analytical_skills",
    "research_skills",
    "presentation_skills",
    "organizational_skills",
]

ExportSection = Literal["profile", "personal_history", "personal_memory", "work_context"]
ToolVersions = Annotated[dict[str, Version], Field(max_length=30)]


class DataExportWrite(LobbyModel):
    format: Literal["json", "markdown"]
    explicit_consent: Literal[True]
    sections: Annotated[set[ExportSection], Field(min_length=1)] = Field(
        default_factory=lambda: {"profile"}
    )


class DataExportView(LobbyModel):
    export_id: UUID
    format: Literal["json", "markdown"]
    expires_at: datetime
    status: Literal["ready", "revoked", "expired"]


class DataTransferWrite(LobbyModel):
    source_project_id: UUID
    source_version: Version
    expected_version: Version
    fields: set[ProfileField] = Field(default_factory=set)
    explicit_consent: Literal[True]
    source_tools: ToolVersions = Field(default_factory=dict)
    target_tools: ToolVersions = Field(default_factory=dict)

    @model_validator(mode="after")
    def check_selection(self):
        if (
            not (self.fields or self.source_tools)
            or self.source_tools.keys() != self.target_tools.keys()
        ):
            raise ValueError("Выберите поля или версии инструментов в обоих проектах.")
        return self


class DataTransferView(LobbyModel):
    version: int
    fields: list[ProfileField]
    tools: list[str] = Field(default_factory=list)


@router.post("/exports", response_model=DataExportView, status_code=201)
def export(
    project_id: UUID,
    body: DataExportWrite,
    key: Key,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
):
    with auth.database.transaction(write=True) as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        return personal_data.issue(
            repo.connection, str(project_id), user.id, key, body.format, int(time()), body.sections
        )


@router.get("/exports/{export_id}/download")
def download(project_id: UUID, export_id: UUID, user: CurrentUser, token: CookieToken, auth: Auth):
    with auth.database.transaction() as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        body, media_type, extension = personal_data.download(
            repo.connection, str(project_id), user.id, str(export_id), int(time())
        )
    return Response(
        content=body,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="hakai-profile.{extension}"',
            "Cache-Control": "no-store",
        },
    )


@router.delete("/exports/{export_id}", status_code=204)
def revoke(project_id: UUID, export_id: UUID, user: CurrentUser, token: CookieToken, auth: Auth):
    with auth.database.transaction(write=True) as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        personal_data.revoke(repo.connection, str(project_id), user.id, str(export_id), int(time()))
    return Response(status_code=204)


@router.post("/transfers", response_model=DataTransferView)
def transfer(
    project_id: UUID,
    body: DataTransferWrite,
    key: Key,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
    lobby: Lobby,
):
    with auth.database.transaction(write=True) as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        return personal_data.transfer(repo, lobby, str(project_id), user.id, key, body)
