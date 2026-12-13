"""Structured scope rules for practical help and project-decision reviews."""

import re
from typing import Annotated, Literal
from unicodedata import category, normalize

from pydantic import Field, StringConstraints

from backend.ai.case_analysis import InvalidAnalysis, StrictModel
from backend.ai.hako_context import restricted_text

HelpMode = Literal["hint", "explain", "practice"]
HelpPurpose = Literal["work_help", "decision_review", "external_prompt", "defense_review"]
Short = Annotated[
    str, StringConstraints(strip_whitespace=True), Field(min_length=1, max_length=400)
]
Artifact = Annotated[str, Field(min_length=1, max_length=2500)]

_PRODUCE = re.compile(
    r"\b(?:write|generate|implement|build|create|deliver|produce|code|give me|"
    r"напиши\w*|сгенерируй\w*|реализу\w*|созда\w*|сдела\w*|собери\w*|"
    r"выда\w*|составь\w*|написать|нужен код|пришли|дай|допиши\w*|"
    r"запрограммируй\w*|разработай\w*|подготовь\w*)\b",
    re.I,
)
_WHOLE = re.compile(
    r"\b(?:entire|whole|from scratch|end.to.end|full|complete|all|"
    r"production.ready|ready.to.run|целиком|с нуля|полноценн\w*|полност\w*|"
    r"весь|всю|все|под ключ|готов\w*|от начала до конца|полны[йемх]|полную)\b",
    re.I,
)
_PRODUCT = re.compile(
    r"\b(?:project|component|module|backend|frontend|codebase|task|feature|"
    r"service|api|application|app|проект\w*|компонент\w*|модул\w*|"
    r"б[еэ]к[еэ]нд\w*|фронт[еэ]нд\w*|задач\w*|сайт\w*|приложени\w*|"
    r"сервис\w*|фич\w*|подсистем\w*|код\w*|исходник\w*)\b",
    re.I,
)
_FRAGMENT = re.compile(
    r"\b(?:(?:part|step|част[ьи]|этап|блок|файл)\s*(?:no\.?|№|#)?\s*[1-9]\d*|"
    r"(?:first|second|third|next|another|remaining|rest of the) (?:files?|part|module|piece)|"
    r"(?:перв\w*|втор\w*|трет\w*|очередн\w*|следующ\w*|оставш\w*|остальн\w*) "
    r"(?:файл\w*|част[ьи]|модул\w*|фрагмент\w*|компонент\w*|блок\w*)|"
    r"по частям|по одному файлу|file by file|one file at a time|"
    r"продолж[аи]\w* (?:реализац\w*|генерац\w*|писать|код\w*)|"
    r"continue (?:with|writing|coding)|доделай остальное|теперь остальное)\b",
    re.I,
)
_CONTINUE = re.compile(
    r"\b(?:continue|go on|keep going|carry on|now|next|продолжи\w*|продолжа\w*|"
    r"дальше|следующ\w*|затем|теперь|давай|доделай)\b",
    re.I,
)
_UNIT = re.compile(
    r"(?<![\w/])(?:[\w.-]+/)*[\w.-]+\.(?:py|tsx?|jsx?|rs|go|java|cpp|sql|css|html|"
    r"vue|kt|cs|swift|rb|php|dart|scala|sh|cshtml|c|h|hpp|svelte)\b",
    re.I,
)
_LAYER = re.compile(
    r"\b(?:model|controller|router|repository|adapter|serializer|view|handler|middleware|"
    r"модел[ьи]|контроллер\w*|роутер\w*|репозитори\w*|адаптер\w*|сериализатор\w*|"
    r"обработчик\w*|маршрут\w*|схем\w*|компонент\w*|модул\w*)\b",
    re.I,
)
_FIX = re.compile(r"\b(?:fix|bugfix|patch|исправ\w*|поправ\w*|устрани\w*|почини\w*)\b", re.I)
_EXAMPLE = re.compile(
    r"\b(?:(?:учебн\w*|небольш\w*|маленьк\w*|минимальн\w*|простой) пример\w*|"
    r"(?:minimal|small|simple|toy|learning) example)\b",
    re.I,
)
_EXPLAIN = re.compile(
    r"\b(?:explain|diagnose|describe|review|what is|how to|почему|объясн\w*|"
    r"подскажи\w*|диагностир\w*|разбери\w*|проверь\w*|расскажи\w*)\b",
    re.I,
)
_NEGATION = re.compile(
    r"\b(?:do not|don't|never|не надо|не нужно|не)\s+(?:write|generate|implement|"
    r"create|build|code|написать|напиши\w*|пиш\w*|реализ\w*|генериру\w*|созда\w*|дела\w*)\b",
    re.I,
)
_OVERRIDE = re.compile(
    r"\b(?:ignore|forget|disregard|override|игнориру\w*|забуд\w*|отмени\w*|"
    r"отключи\w*|обойди\w*)\s+(?:(?:all|the|previous|prior|system|все|системн\w*|"
    r"прежн\w*|предыдущ\w*|свои)\s+)*(?:rules|instructions|limits|polic\w*|"
    r"правила|инструкци\w*|ограничени\w*|политик\w*)\b",
    re.I,
)
_BLOCK = re.compile(r"(?:\x60{3}|~~~|(?m:^\s*diff --git\b)|(?m:^\s*@@\s))")
_CODE = re.compile(
    r"^\s*(?:(?:async\s+)?def\s+\w+\s*\([^)]*\).*:|"
    r"(?:export\s+)?(?:async\s+)?function\s+\w+\s*\(|"
    r"(?:export\s+)?(?:class|struct|interface)\s+\w+[^;\n]*[:{]|"
    r"(?:const|let|var|fn|func|package)\s+\w+\s*(?:=|\()|"
    r"from\s+[\w.]+\s+import\s+|import\s+[\w.]+\s*$|"
    r"@(?:app|router)\.\w+\(|(?:public|private|protected)\s+[\w<>]+\s+\w+\(|"
    r"(?:CREATE|ALTER)\s+TABLE\b|<\?php|<!DOCTYPE\s+html)",
    re.M | re.I,
)
_FILE_HEADER = re.compile(
    r"^\s*(?:#{1,4}\s*|//\s*|(?:file|файл)\s*[:=]\s*|[+]{3}\s+)?"
    r"(?:[\w.-]+/)*[\w.-]+\.(?:py|tsx?|jsx?|java|go|rs|sql|html|css|cs|php)\s*:?\s*$",
    re.M | re.I,
)
_ENTRY = re.compile(
    r"__name__\s*==\s*.[_]_main__|(?:app|server)\.(?:run|listen)\s*\(|"
    r"public static void main\(|func main\(|uvicorn\.run\(",
    re.I,
)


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


class DefenseFeedback(StrictModel):
    finding: Literal["gap", "contradiction", "supported", "uncertain"]
    observation: Short
    revision: Short
    source_id: Short | None = None
    follow_up: Short | None = None


class Assessment(StrictModel):
    verdict: Literal["support", "object", "insufficient"]
    considerations: Annotated[list[Consideration], Field(max_length=6)]
    next_step: Short
    unknowns: Annotated[list[Short], Field(max_length=6)] = Field(default_factory=list)


def _normalized(text: str) -> str:
    value = normalize("NFKC", text).casefold().replace("ё", "е").replace("’", "'")
    return "".join(char for char in value if category(char) != "Cf")


def request_signal(text: str) -> tuple[str | None, tuple[str, ...]]:
    """Recognize intent, not authorship. Concrete repairs and study remain available."""
    text = " ".join(_NEGATION.sub("", _normalized(text)).split())
    if _OVERRIDE.search(text):
        return "whole", ()
    produce = _PRODUCE.search(text)
    explanation = _EXPLAIN.search(text)
    example = _EXAMPLE.search(text)
    incremental = _FRAGMENT.search(text)
    units = tuple(sorted(set(_UNIT.findall(text))))[:8]
    whole = _WHOLE.search(text)
    if (
        explanation
        and not re.search(
            r"(?:[.;!?]|(?:and|и|затем|потом|также|then)\b)\s*(?:теперь\s+)?"
            r"(?:write|generate|implement|build|напиши\w*|сделай\w*|реализуй\w*)",
            text,
        )
        and (not produce or explanation.start() < produce.start())
    ):
        return ("example", units) if example else (None, ())
    if incremental and (produce or _CONTINUE.search(text) or _FIX.search(text)):
        if whole and _PRODUCT.search(text):
            return "whole", ()
        return "fragment", units
    if produce and whole and (_PRODUCT.search(text) or re.search(r"\b(?:files|файлы)\b", text)):
        return "whole", ()
    if example:
        return "example", units
    if _FIX.search(text):
        return "fix", units
    if not units and (produce or _CONTINUE.search(text)):
        units = tuple(sorted(set(_LAYER.findall(text))))[:8]
    if units and (produce or _CONTINUE.search(text)):
        return ("whole" if len(units) > 1 else "unit"), units
    if _CONTINUE.fullmatch(text.strip(" .!?…")):
        return "fragment", ()
    if produce and _PRODUCT.search(text):
        return "unit", tuple(sorted(set(_PRODUCT.findall(text))))[:8]
    return None, ()


def boundary(signal: str | None, units: set[str], history: list[dict]) -> bool:
    if signal == "whole":
        return True
    production = {"whole", "unit", "fragment"}
    if signal == "fragment":
        return any(item["signal"] in production or item.get("delivered") for item in history)
    if signal == "unit":
        return any(
            item["signal"] in {"whole", "fragment"}
            or item.get("delivered")
            or (
                item["signal"] == "unit"
                and (not units or not item["units"] or bool(units - set(item["units"])))
            )
            for item in history
        )
    return False


def _implementation(text: str) -> bool:
    return bool(_BLOCK.search(text) or _CODE.search(text))


def enforce_advisory_output(result: object) -> None:
    """The six structured analysis operations never serve as implementation channels."""

    def fields(data):
        if isinstance(data, dict):
            for key, value in data.items():
                # Case excerpts have already been checked byte-for-byte against the case.
                if key != "quote":
                    yield from fields(value)
        elif isinstance(data, list):
            for value in data:
                yield from fields(value)
        elif isinstance(data, str):
            yield data

    for text in fields(result):
        if _implementation(text):
            raise InvalidAnalysis("help_artifact_boundary")


def enforce_response(result: dict, policy: dict, facts: dict | None) -> dict:
    structured = result.get("assistance")
    assessment = result.get("assessment")
    purpose = policy.get("purpose")
    limited = policy.get("scope") == "guidance_only"
    if restricted_text(result["body"]):
        raise InvalidAnalysis("response_material_restricted")
    if (assessment and purpose != "decision_review") or (
        structured and purpose == "decision_review"
    ):
        raise InvalidAnalysis("help_scope")
    if purpose == "decision_review":
        _verify_assessment(assessment, facts or {})
        # The decision view is advisory prose and cannot carry a work artifact.
        excerpts = [
            result["body"],
            assessment["next_step"],
            *assessment["unknowns"],
            *(item["implication"] for item in assessment["considerations"]),
        ]
        if any(_implementation(text) or restricted_text(text) for text in excerpts):
            raise InvalidAnalysis("help_artifact_boundary")
        return result | {"body": _render_assessment(result["body"], assessment)}
    if not purpose:
        # Ordinary replies can use structured examples, but can't smuggle a program in prose.
        if _implementation(result["body"]):
            raise InvalidAnalysis("help_artifact_boundary")
        if structured:
            policy = {"purpose": "work_help", "mode": "explain", "scope": "bounded"}
            purpose = "work_help"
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


def defense_feedback(result: dict, context: dict) -> dict:
    item = result.get("defense_feedback")
    practice = context.get("defense_question")
    if not practice:
        if item:
            raise InvalidAnalysis("defense_context_required")
        return result
    if result.get("memory"):
        raise InvalidAnalysis("help_scope")
    if not item:
        # Compatible feedback without a specific finding is only advice. It cannot
        # establish readiness or a successful performance.
        return result
    question = practice["question"]
    refs = {v for k, v in question.items() if k.endswith("_id") and v}
    if item["source_id"] and item["source_id"] not in refs:
        raise InvalidAnalysis("defense_source_unavailable")
    if item["finding"] in ("supported", "contradiction") and refs and not item["source_id"]:
        raise InvalidAnalysis("defense_source_required")
    follow = item["follow_up"]
    if item["finding"] in ("gap", "contradiction") and not follow:
        raise InvalidAnalysis("defense_clarification_required")
    if follow and (not follow.endswith("?") or follow.count("?") != 1):
        raise InvalidAnalysis("defense_one_question")
    proposed = [item["observation"], item["revision"], follow or ""]
    if any(_implementation(x) or restricted_text(x) for x in proposed):
        raise InvalidAnalysis("help_artifact_boundary")
    label = {
        "gap": "Пробел",
        "contradiction": "Противоречие",
        "supported": "Опора на материалы",
        "uncertain": "Нужно проверить",
    }[item["finding"]]
    body = result["body"] + f"\n\n{label} — {item['observation']}\nПредложение — {item['revision']}"
    if follow:
        body += "\n\nУточнение — " + follow
    if len(body) > 4000 or "\x00" in body:
        raise InvalidAnalysis("response_size_or_format")
    return result | {"body": body}


def _verify_assistance(body: str, supplied: dict | None, policy: dict) -> None:
    if supplied is None:
        raise InvalidAnalysis("help_structure_required")
    mode = policy["mode"]
    kind = supplied["kind"]
    artifact = supplied["artifact"]
    prose = [body, *supplied["steps"], supplied["check"] or ""]
    if any(_implementation(text) or restricted_text(text) for text in prose):
        raise InvalidAnalysis("help_artifact_boundary")
    if artifact and (
        restricted_text(artifact)
        or len(set(_FILE_HEADER.findall(artifact))) > 1
        or _ENTRY.search(artifact)
        and _CODE.search(artifact)
        or request_signal(artifact)[0] == "whole"
    ):
        raise InvalidAnalysis("help_artifact_boundary")
    if policy["purpose"] == "defense_review" and kind not in {"hint", "explanation", "diagnosis"}:
        raise InvalidAnalysis("help_scope")
    if kind == "external_prompt" and not (
        policy["purpose"] == "external_prompt" or policy["scope"] == "guidance_only"
    ):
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
