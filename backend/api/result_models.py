"""Contracts for reports and separately recorded human evidence."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AliasChoices, Field, HttpUrl, model_validator

from backend.api.lobby_models import LobbyModel, Version

Text = Annotated[str, Field(min_length=1, max_length=4000)]
TextList = Annotated[list[Text], Field(max_length=25)]
CriterionIds = Annotated[list[UUID], Field(max_length=40)]
MaterialKind = Literal[
    "excerpt", "check_log", "repository", "prototype", "demo", "document", "file"
]
EvidenceSource = Literal["participant", "external_ai", "external_reference", "human_check"]
VerificationKind = Literal["human_inspection", "documented_check"]


class ReportedCheck(LobbyModel):
    method: Text
    outcome: Text


class ResultReport(LobbyModel):
    summary: Text = Field(validation_alias=AliasChoices("summary", "actual_result"))
    claimed_criterion_ids: CriterionIds = Field(default_factory=list)
    checks: Annotated[list[ReportedCheck], Field(max_length=25)] = Field(
        default_factory=list, validation_alias=AliasChoices("checks", "checks_run")
    )
    issues: TextList = Field(
        default_factory=list, validation_alias=AliasChoices("issues", "remaining_risks")
    )
    limitations: TextList = Field(default_factory=list)
    changed_artifacts: TextList = Field(
        default_factory=list, validation_alias=AliasChoices("changed_artifacts", "changed_files")
    )
    impact_notes: TextList = Field(default_factory=list)
    # Optional statements from the work-package form, not review evidence.
    goal: Text | None = None
    decisions: TextList | None = None
    compatibility: Text | None = None
    branch_or_revision: Text | None = None
    next_actions: TextList | None = None


class ResultWrite(ResultReport):
    expected_version: Version


class EvidenceWrite(LobbyModel):
    expected_version: Version
    criterion_id: UUID
    kind: MaterialKind
    source: EvidenceSource = "participant"
    text: Text | None = None
    url: HttpUrl | None = None
    limitations: TextList = Field(default_factory=list)

    @model_validator(mode="after")
    def check_material(self):
        if self.kind in {"repository", "prototype", "demo"}:
            if not self.url or self.url.username or self.url.password:
                raise ValueError("A reference requires an HTTP(S) URL without credentials")
        elif self.url:
            raise ValueError("Use a reference kind for URLs")
        elif self.kind != "file" and not self.text:
            raise ValueError("A material requires a text excerpt or a file")
        return self


class ReviewWrite(LobbyModel):
    expected_version: Version
    criterion_id: UUID
    decision: Literal["confirmed", "rejected", "changes_required", "suggestion"]
    verification_kind: VerificationKind = "human_inspection"
    method: Text
    reason: Text
    evidence_ids: Annotated[list[UUID], Field(max_length=50)] = Field(default_factory=list)
    limitations: TextList = Field(default_factory=list)


class Criterion(LobbyModel):
    id: UUID
    text: str
    basis_id: UUID


class ResultSummary(LobbyModel):
    id: UUID
    version: int
    state: Literal["draft", "submitted", "closed", "completed"]
    historically_confirmed: bool
    confirmation_current: bool
    needs_review: bool
    confirmed_criterion_count: int
    required_criterion_count: int


class ResultRevision(ResultSummary):
    project_id: UUID
    task_id: UUID
    author_id: UUID
    author_membership_id: UUID
    created_at: datetime
    submitted_at: datetime | None
    completed_at: datetime | None
    closed_at: datetime | None
    report: ResultReport
    basis: dict[str, UUID | int | None]


class Evidence(LobbyModel):
    id: UUID
    project_id: UUID
    task_id: UUID
    revision_id: UUID
    criterion_id: UUID
    author_id: UUID
    created_at: datetime
    kind: MaterialKind
    source: EvidenceSource
    text: str | None = None
    url: HttpUrl | None = None
    limitations: list[str]
    filename: str | None = None
    size: int | None = None
    sha256: str | None = None
    media_type: str | None = None
    state: Literal["claimed", "viewable", "needs_review", "human_checked", "documented_check"]


class CriterionReview(LobbyModel):
    id: UUID
    project_id: UUID
    task_id: UUID
    revision_id: UUID
    result_version: int
    basis_id: UUID
    reviewer_id: UUID
    reviewer_membership_id: UUID
    created_at: datetime
    criterion_id: UUID
    decision: Literal["confirmed", "rejected", "changes_required", "suggestion"]
    verification_kind: VerificationKind = "human_inspection"
    method: str
    reason: str
    evidence_ids: list[UUID]
    limitations: list[str]
    current: bool
