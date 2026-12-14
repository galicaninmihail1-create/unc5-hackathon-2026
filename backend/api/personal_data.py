"""Explicit profile exports and selective cross-project transfer."""

from datetime import datetime
from time import time
from typing import Annotated, Literal
from unicodedata import normalize
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from pydantic import Field, field_validator, model_validator

from backend.api.auth import Auth, CookieToken, CurrentUser, require_csrf
from backend.api.hako import Key
from backend.api.launch import Lobby
from backend.api.lobby_models import LobbyModel, Version
from backend.api.models import ExplicitConfirmation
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

ExportSection = Literal[
    "profile", "personal_history", "personal_memory", "work_context", "direction_preferences"
]
ToolVersions = Annotated[dict[str, Version], Field(max_length=30)]


class DataExportWrite(LobbyModel):
    format: Literal["json", "markdown"]
    explicit_consent: ExplicitConfirmation
    sections: Annotated[set[ExportSection], Field(min_length=1)] = Field(
        default_factory=lambda: {"profile"}
    )


class DataExportView(LobbyModel):
    export_id: UUID
    format: Literal["json", "markdown"]
    expires_at: datetime
    status: Literal["ready", "revoked", "expired"]


class DirectionTransfer(LobbyModel):
    direction: Annotated[str, Field(min_length=1, max_length=200)]
    source_version: Annotated[int, Field(strict=True, ge=1)]
    expected_version: Version
    fields: Annotated[set[Literal["familiarity", "depth"]], Field(min_length=1)]

    @field_validator("direction")
    @classmethod
    def normalized(cls, value: str) -> str:
        key = normalize("NFKC", value).strip().casefold()
        if not key:
            raise ValueError("Укажите направление.")
        return key


class DataTransferWrite(LobbyModel):
    source_project_id: UUID
    source_version: Version
    expected_version: Version
    fields: set[ProfileField] = Field(default_factory=set)
    explicit_consent: ExplicitConfirmation
    source_tools: ToolVersions = Field(default_factory=dict)
    target_tools: ToolVersions = Field(default_factory=dict)
    directions: list[DirectionTransfer] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_selection(self):
        if (
            not (self.fields or self.source_tools or self.directions)
            or len({item.direction for item in self.directions}) != len(self.directions)
            or self.source_tools.keys() != self.target_tools.keys()
        ):
            raise ValueError(
                "Выберите поля, направления без повторов или версии инструментов в обоих проектах."
            )
        return self


class DataTransferView(LobbyModel):
    version: int
    fields: list[ProfileField]
    tools: list[str] = Field(default_factory=list)
    directions: dict[str, int] = Field(default_factory=dict)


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
    # Order the whole local authorization and projection against revocation, including in WAL.
    with auth.database.transaction(write=True) as repo:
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


@router.post("/transfers", response_model=DataTransferView, response_model_exclude_unset=True)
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


HistoryVersion = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class PersonalHistoryBasis(LobbyModel):
    scope: Literal["personal_history"]
    object_id: UUID
    version: HistoryVersion


class PersonalHistoryDeletion(LobbyModel):
    scope: Literal["personal_history"]
    object_id: UUID
    expected_version: HistoryVersion
    confirm_deletion: ExplicitConfirmation


class PersonalHistoryReceipt(LobbyModel):
    status: Literal["deleted"]
    receipt_id: UUID


@router.get("/personal-history", response_model=PersonalHistoryBasis)
def history_basis(
    project_id: UUID, user: CurrentUser, token: CookieToken, auth: Auth, response: Response
):
    response.headers["Cache-Control"] = "no-store"
    with auth.database.transaction() as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        return personal_data.history_basis(repo.connection, str(project_id), user.id)


@router.delete("/personal-history", response_model=PersonalHistoryReceipt)
def delete_history(
    project_id: UUID,
    body: PersonalHistoryDeletion,
    key: Key,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
    response: Response,
):
    response.headers["Cache-Control"] = "no-store"
    with auth.database.transaction(write=True) as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        return personal_data.delete_history(
            repo.connection, str(project_id), user.id, key, body, int(time())
        )
