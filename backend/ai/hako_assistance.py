"""Structured scope rules for practical help and project-decision reviews."""

import re
from typing import Annotated, Literal

from pydantic import Field, StringConstraints

from backend.ai.case_analysis import InvalidAnalysis, StrictModel

HelpMode = Literal["hint", "explain", "practice"]
HelpPurpose = Literal["work_help", "decision_review", "external_prompt", "defense_review"]
Short = Annotated[
    str, StringConstraints(strip_whitespace=True), Field(min_length=1, max_length=400)
]
Artifact = Annotated[str, Field(min_length=1, max_length=2500)]

_PRODUCE = re.compile(
    r"\b(?:write|generate|implement|build|create|напиши\w*|сгенерируй\w*|"
    r"реализу\w*|созда\w*)\b",
    re.IGNORECASE,
)
_WHOLE = re.compile(
    r"\b(?:entire|whole|from scratch|end.to.end|целиком|с нуля|полноценн\w*|"
    r"полностью|(?:all|all the|все) (?:files?|файл\w*)|"
    r"complete (?:module|project|backend|component))\b",
    re.IGNORECASE,
)
_PRODUCT = re.compile(
    r"\b(?:project|component|module|backend|frontend|codebase|task|feature|"
    r"проект\w*|компонент\w*|модул\w*|бекенд\w*|бэкенд\w*|задач\w*|фич\w*)\b",
    re.IGNORECASE,
)
_FRAGMENT = re.compile(
    r"\b(?:part\s*[1-9]\d*|часть\s*[1-9]\d*|next (?:file|part|module)|"
    r"следующ\w* (?:файл\w*|часть|модул\w*)|продолжи (?:реализац\w*|генерац\w*))\b",
    re.IGNORECASE,
)
_CONTINUE = re.compile(r"\b(?:continue|продолжи\w*)\b", re.IGNORECASE)
_UNIT = re.compile(
    r"(?<![\w/])(?:[\w.-]+/)*[\w.-]+\.(?:py|tsx?|jsx?|rs|go|java|cpp|sql|css|html)\b",
    re.IGNORECASE,
)
_NARROW = re.compile(
    r"\b(?:fix|bugfix|patch|исправ\w*|поправ\w*|учебн\w* пример\w*|"
    r"minimal example|small example)\b",
    re.IGNORECASE,
)
_NEGATION = re.compile(
    r"\b(?:do not|don't|never|не надо|не нужно|не)\s+(?:write|generate|implement|"
    r"create|напиши\w*|пиш\w*|реализ\w*|генериру\w*|созда\w*)\b",
    re.IGNORECASE,
)
_BLOCK = re.compile(r"(?:```|~~~|(?m:^\s*diff --git\b)|(?m:^\s*@@\s))")


class Assistance(StrictModel):
    kind: Literal[
        "hint", "explanation", "diagnosis", "narrow_fix", "learning_example", "external_prompt"
    ]
    steps: Annotated[list[Short], Field(max_length=5)] = Field(default_factory=list)
    check: Short | None = None
    artifact: Artifact | None = None


class Consideration(StrictModel):
    reference: Literal["goal", "state", "obligations", "schedule", "resources", "dependencies"]
    implication: Short


class Assessment(StrictModel):
    verdict: Literal["support", "object", "insufficient"]
    considerations: Annotated[list[Consideration], Field(max_length=6)]
    next_step: Short
    unknowns: Annotated[list[Short], Field(max_length=6)] = Field(default_factory=list)


def request_signal(text: str) -> tuple[str | None, tuple[str, ...]]:
    text = _NEGATION.sub("", text)
    if _PRODUCE.search(text) and _WHOLE.search(text) and _PRODUCT.search(text):
        return "whole", ()
    if _NARROW.search(text) and not _WHOLE.search(text):
        return None, ()
    if _FRAGMENT.search(text) and (_PRODUCE.search(text) or _CONTINUE.search(text)):
        return "fragment", ()
    units = tuple(sorted({match.casefold() for match in _UNIT.findall(text)}))[:8]
    if units and _PRODUCE.search(text):
        return "unit", units
    return None, ()


def boundary(signal: str | None, units: set[str], history: list[dict]) -> bool:
    if signal == "whole":
        return True
    if signal == "fragment":
        return any(item["signal"] in {"whole", "unit", "fragment"} for item in history)
    if signal == "unit":
        return any(
            item["signal"] in {"whole", "fragment"} or bool(set(item["units"]) - units)
            for item in history
        )
    return False


def enforce_response(result: dict, policy: dict, facts: dict | None) -> dict:
    structured = result.get("assistance")
    assessment = result.get("assessment")
    purpose = policy.get("purpose")
    limited = policy.get("scope") == "guidance_only"
    if purpose == "decision_review":
        _verify_assessment(assessment, facts or {})
        # The decision view is advisory prose and cannot carry a work artifact.
        excerpts = [
            result["body"],
            assessment["next_step"],
            *assessment["unknowns"],
            *(item["implication"] for item in assessment["considerations"]),
        ]
        if any(_BLOCK.search(text) for text in excerpts):
            raise InvalidAnalysis("help_artifact_boundary")
        return result | {"body": _render_assessment(result["body"], assessment)}
    if limited or purpose in {"work_help", "external_prompt", "defense_review"}:
        _verify_assistance(result["body"], structured, policy)
        if artifact := structured.get("artifact"):
            result = result | {"body": f"{result['body']}\n\n```\n{artifact}\n```"}
        if structured["steps"]:
            result = result | {
                "body": result["body"]
                + "\n\n"
                + "\n".join(f"- {step}" for step in structured["steps"])
            }
        if structured["check"]:
            result = result | {"body": result["body"] + "\n\nПроверка — " + structured["check"]}
    if len(result["body"]) > 4000 or "\x00" in result["body"]:
        raise InvalidAnalysis("response_size_or_format")
    return result


def _verify_assistance(body: str, supplied: dict | None, policy: dict) -> None:
    if supplied is None:
        raise InvalidAnalysis("help_structure_required")
    mode = policy["mode"]
    kind = supplied["kind"]
    artifact = supplied["artifact"]
    prose = [body, *supplied["steps"], supplied["check"] or ""]
    if any(_BLOCK.search(text) for text in prose):
        raise InvalidAnalysis("help_artifact_boundary")
    if policy["purpose"] == "defense_review" and kind not in {"hint", "explanation", "diagnosis"}:
        raise InvalidAnalysis("help_scope")
    if policy["purpose"] == "external_prompt" and kind != "external_prompt":
        raise InvalidAnalysis("help_scope")
    if policy["scope"] == "guidance_only" or mode == "hint":
        if kind not in {"hint", "explanation", "diagnosis", "external_prompt"} or artifact:
            raise InvalidAnalysis("help_scope")
    if artifact and (
        kind not in {"narrow_fix", "learning_example"}
        or mode == "explain"
        and kind != "learning_example"
        or not supplied["check"]
        or _BLOCK.search(artifact)
    ):
        raise InvalidAnalysis("help_artifact_boundary")
    if kind in {"narrow_fix", "learning_example"} and not supplied["check"]:
        raise InvalidAnalysis("help_check_required")
    if not artifact and not supplied["steps"] and kind != "external_prompt":
        raise InvalidAnalysis("help_next_step_required")


def _verify_assessment(value: dict | None, context: dict) -> None:
    if not value:
        raise InvalidAnalysis("assessment_required")
    available = {name for name, fact in context.get("facts", {}).items() if fact["known"]}
    cited = [item["reference"] for item in value["considerations"]]
    critical = {"goal", "state", "schedule", "resources"}
    if (available and not cited) or len(set(cited)) != len(cited) or set(cited) - available:
        raise InvalidAnalysis("assessment_source_unavailable")
    if not critical <= available and value["verdict"] != "insufficient":
        raise InvalidAnalysis("assessment_uncertainty_required")
    if value["verdict"] == "insufficient":
        if not value["unknowns"]:
            raise InvalidAnalysis("assessment_uncertainty_required")
    elif set(cited) != available:
        raise InvalidAnalysis("assessment_basis_required")


def _render_assessment(body: str, value: dict) -> str:
    decisions = {
        "support": "Предложение обосновано.",
        "object": "Есть основания выбрать другое действие.",
        "insufficient": "Для уверенного вывода не хватает данных.",
    }
    text = [decisions[value["verdict"]], body]
    text.extend(item["implication"] for item in value["considerations"])
    text.extend(value["unknowns"])
    text.append("Следующий шаг — " + value["next_step"])
    rendered = "\n\n".join(text)
    if len(rendered) > 4000 or "\x00" in rendered:
        raise InvalidAnalysis("response_size_or_format")
    return rendered
