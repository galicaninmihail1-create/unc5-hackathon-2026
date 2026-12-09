"""Case and requirements API schemas."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

from backend.api.lobby_models import Version

FileKind = Literal["manual", "pdf", "docx", "txt"]
SegmentKind = Literal["page", "paragraph", "text"]
Origin = Literal["organizer", "team_decision", "assumption", "interpretation", "recommendation"]
Category = Literal[
    "required_functionality",
    "additional_functionality",
    "judging_criterion",
    "technical_constraint",
    "organizational_constraint",
    "deliverable",
    "ambiguity",
    "open_question",
]
Review = Literal["pending", "confirmed", "rejected"]
Offset = Annotated[int, Field(ge=0, le=100_000, strict=True)]
ShortText = Annotated[str, Field(max_length=1000)]
Quote = Annotated[str, Field(min_length=1, max_length=4000)]


class CaseModel(BaseModel):
    # Quote offsets refer to the exact persisted codepoints.
    model_config = ConfigDict(extra="forbid")


class ManualCase(CaseModel):
    expected_version: Version
    text: Annotated[str, Field(min_length=1, max_length=100_000)]


class Segment(CaseModel):
    kind: SegmentKind
    index: int
    start: int
    end: int


class CaseSummary(CaseModel):
    id: UUID
    project_id: UUID
    version: int
    author_id: UUID
    created_at: datetime
    source_type: FileKind
    filename: str | None
    sha256: str
    extraction_status: Literal["ready", "failed"]
    extraction_error: str | None
    unreadable_pages: list[int]


class CaseVersion(CaseSummary):
    text: str
    segments: list[Segment]


class Source(CaseModel):
    case_version_id: UUID
    kind: Literal["case", "organizer_clarification"] = "case"
    quote: Quote
    start: Offset
    end: Offset
    segment_kind: SegmentKind | None = None
    segment_index: Annotated[int, Field(ge=1, le=2000, strict=True)] | None = None
    clarification_label: Annotated[str, Field(min_length=1, max_length=200)] | None = None
    clarification_text: Annotated[str, Field(min_length=1, max_length=8000)] | None = None

    @model_validator(mode="after")
    def fields_match_kind(self) -> "Source":
        if self.kind == "case" and (
            self.clarification_label is not None or self.clarification_text is not None
        ):
            raise ValueError("У цитаты кейса нет отдельного текста уточнения.")
        if self.kind == "organizer_clarification" and (
            not (self.clarification_label or "").strip()
            or not (self.clarification_text or "").strip()
            or self.segment_kind is not None
            or self.segment_index is not None
        ):
            raise ValueError(
                "Для уточнения укажите его источник и текст без номера сегмента кейса."
            )
        if (self.segment_index is None) != (self.segment_kind is None):
            raise ValueError("Укажите вид и номер сегмента вместе.")
        return self


class RequirementInput(CaseModel):
    id: UUID | None = None
    description: Annotated[str, Field(min_length=1, max_length=3000)]
    category: Category
    origin: Origin
    mandatory: StrictBool
    source: Source | None = None
    review_status: Review = "pending"
    review_note: ShortText = ""
    weight: Annotated[float, Field(gt=0, le=100, allow_inf_nan=False)] | None = None
    points: Annotated[float, Field(ge=0, le=1_000_000, allow_inf_nan=False)] | None = None

    @model_validator(mode="after")
    def check_review_fields(self) -> "RequirementInput":
        if not self.description.strip():
            raise ValueError("Введите формулировку требования.")
        if self.origin in {"assumption", "interpretation", "recommendation"} and (
            self.mandatory or self.review_status == "confirmed"
        ):
            raise ValueError(
                "Предположение, интерпретация или рекомендация не считаются подтверждёнными."
            )
        if self.review_status == "rejected" and not self.review_note.strip():
            raise ValueError("Укажите причину отклонения.")
        if self.review_status == "confirmed" and self.category in {"ambiguity", "open_question"}:
            raise ValueError("Открытый вопрос или неоднозначность остаются неподтверждёнными.")
        if self.weight is not None or self.points is not None:
            if (
                self.category != "judging_criterion"
                or self.origin != "organizer"
                or not self.source
            ):
                raise ValueError("Баллы или вес разрешены только для критериев с источником.")
        return self


class RequirementItem(RequirementInput):
    id: UUID
    author_id: UUID


class DraftWrite(CaseModel):
    case_version_id: UUID
    expected_version: Version
    reason: ShortText = ""
    items: Annotated[list[RequirementInput], Field(max_length=100)]


class ApproveRequirements(CaseModel):
    case_version_id: UUID
    expected_version: Annotated[int, Field(ge=1, strict=True)]
    reason: ShortText = ""


class RevisionSummary(CaseModel):
    id: UUID
    project_id: UUID
    case_version_id: UUID
    draft_version: int
    kind: Literal["draft", "approved"]
    author_id: UUID
    created_at: datetime
    reason: str


class RequirementRevision(RevisionSummary):
    items: list[RequirementItem]


class RequirementDiff(CaseModel):
    added: list[UUID]
    changed: list[UUID]
    removed: list[UUID]


class RequirementsState(CaseModel):
    current_case_version_id: UUID | None
    draft_version: int
    draft_needs_review: bool
    needs_review: bool
    draft: RequirementRevision | None
    approved: RequirementRevision | None
    diff: RequirementDiff | None
