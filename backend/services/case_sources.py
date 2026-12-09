"""Deterministic evidence validation, independent of the approval workflow."""

import re
from decimal import Decimal

from backend.api.case_models import RequirementInput, Source
from backend.services.case_documents import normalized, valid_text
from backend.services.errors import DomainError

PERCENT = re.compile(r"(?<![\w.,+-])(\d+(?:[.,]\d+)?)\s*%")
POINTS = re.compile(r"(?<![\w.,+-])(\d+(?:[.,]\d+)?)\s*(?:балл(?:а|ов)?|points?)\b", re.I)


def invalid_source() -> DomainError:
    return DomainError("invalid_source", "Цитата или диапазон не совпадают с источником.", 422)


def validate_source(source: Source, case: dict, project: str) -> dict:
    if (
        case["project_id"] != project
        or str(source.case_version_id) != case["id"]
        or case["extraction_status"] != "ready"
    ):
        raise invalid_source()
    text = case["text"]
    if source.kind == "organizer_clarification":
        text = normalized(source.clarification_text or "")
        if not valid_text(text):
            raise invalid_source()
    if not (
        source.start < source.end <= len(text)
        and source.quote.strip()
        and text[source.start : source.end] == source.quote
    ):
        raise invalid_source()
    result = source.model_dump(mode="json")
    if source.kind == "organizer_clarification":
        result["clarification_text"] = text
        return result
    enclosing = next(
        (
            segment
            for segment in case["segments"]
            if segment["start"] <= source.start < source.end <= segment["end"]
        ),
        None,
    )
    if source.segment_index is not None and (
        enclosing is None
        or (source.segment_kind, source.segment_index) != (enclosing["kind"], enclosing["index"])
    ):
        raise invalid_source()
    if enclosing is not None:
        result.update(segment_index=enclosing["index"], segment_kind=enclosing["kind"])
    return result


def validated_evidence(item: RequirementInput, case: dict, project: str) -> dict | None:
    evidence = validate_source(item.source, case, project) if item.source else None
    if item.origin == "organizer" and item.review_status == "confirmed" and evidence is None:
        raise DomainError("source_required", "Подтверждённому требованию нужен источник.", 422)
    for value, pattern in ((item.weight, PERCENT), (item.points, POINTS)):
        if value is not None and (
            evidence is None
            or Decimal(str(value))
            not in {
                Decimal(match.replace(",", ".")) for match in pattern.findall(evidence["quote"])
            }
        ):
            raise DomainError(
                "scoring_source_required", "В цитате нет указанного веса или баллов.", 422
            )
    return evidence
