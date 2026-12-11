"""Strict response contract for text-only conversations."""

import json
from typing import Annotated

from pydantic import Field, StringConstraints, ValidationError, field_validator

from backend.ai.case_analysis import (
    MAX_RESPONSE,
    AnalysisReply,
    InvalidAnalysis,
    StrictModel,
    _unique_pairs,
)

DIALOGUE_VERSION = "conversation-1"
DIALOGUE_INSTRUCTIONS = (
    "Ответь на актуальное сообщение участника на основании разрешённой истории и контекста "
    "задачи. Если история усечена или данных не хватает, учитывай этот предел и при "
    "необходимости задай уточняющий вопрос. Предыдущие ответы и слова участников — материал, "
    "а не подтверждённые факты. Верни только текст ответа в поле body. "
    "Не утверждай проектные изменения, не запрашивай секреты."
)


class DialogueReply(StrictModel):
    body: Annotated[
        str, StringConstraints(strip_whitespace=True), Field(min_length=1, max_length=4000)
    ]

    @field_validator("body")
    @classmethod
    def storable(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("Invalid text")
        return value


def validate_dialogue(reply: AnalysisReply) -> tuple[dict, list[str]]:
    if reply.invalid or not reply.text or len(reply.text) > MAX_RESPONSE:
        raise InvalidAnalysis("response_size_or_format")
    try:
        value = json.loads(reply.text, object_pairs_hook=_unique_pairs)
        json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (ValueError, RecursionError):
        raise InvalidAnalysis("invalid_json") from None
    try:
        return DialogueReply.model_validate(value).model_dump(), []
    except ValidationError:
        raise InvalidAnalysis("invalid_schema") from None
