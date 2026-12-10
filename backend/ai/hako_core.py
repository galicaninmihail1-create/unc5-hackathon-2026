"""Offline composition for the Hako core. The live worker still uses its existing prompts."""

import json
from dataclasses import dataclass, field
from types import MappingProxyType

from pydantic import BaseModel

from backend.ai.case_analysis import SYSTEM as CASE_SYSTEM
from backend.ai.case_analysis import Analysis
from backend.ai.hako_policies import PERSONA, PERSONA_VERSION, POLICIES, POLICY_VERSION
from backend.ai.launch_analysis import INSTRUCTIONS, SCHEMAS
from backend.database.hako import INSTRUCTION_VERSION, SCHEMA_VERSION

COMPOSITION_VERSION = "hako-compose-1"


@dataclass(frozen=True, slots=True)
class OperationSpec:
    instructions: str
    instruction_version: str
    result_version: str
    result_model: type[BaseModel]


# Keep the versions recorded by the existing queue. The composite prompt additionally
# identifies its persona, policies and composition without changing stored jobs.
_LAUNCH_VERSIONS = {
    "role_suggestion": "launch-1",
    "concept_generation": "concept-2.2",
    "role_refinement": "launch-1",
    "plan_generation": "plan-2.2",
    "result_review": "critical-result-2.2.1",
}

OPERATIONS = MappingProxyType(
    {
        "case_analysis": OperationSpec(CASE_SYSTEM, INSTRUCTION_VERSION, SCHEMA_VERSION, Analysis),
        **{
            name: OperationSpec(INSTRUCTIONS[name], version, version, SCHEMAS[name])
            for name, version in _LAUNCH_VERSIONS.items()
        },
    }
)
PLANNED_OPERATIONS = frozenset(
    {
        "conversation",
        "problem_diagnosis",
        "prompt_generation",
        "package_generation",
        "report_analysis",
        "integration_analysis",
        "risk_analysis",
        "replan_suggestion",
        "discussion_summary",
        "defense_preparation",
        "jury_simulation",
    }
)


@dataclass(frozen=True, slots=True)
class PromptVersions:
    operation: str
    composition: str
    persona: str
    policy: str
    instruction: str
    result: str


@dataclass(frozen=True, slots=True)
class ComposedPrompt:
    system: str = field(repr=False)
    user: str = field(repr=False)
    versions: PromptVersions


def compose_prompt(operation: str, *, context: str, request: str | None = None) -> ComposedPrompt:
    """Compose fixed instructions and a separate data message; callers must authorize context."""
    spec = OPERATIONS.get(operation)
    if spec is None:
        if operation in PLANNED_OPERATIONS:
            raise ValueError("Hako operation is planned and cannot be composed.")
        raise ValueError("Unknown Hako operation.")
    if not isinstance(context, str) or (request is not None and not isinstance(request, str)):
        raise TypeError("Hako prompt data must be text.")

    policies = "\n".join(f"{name}\n{text}" for name, text in POLICIES)
    schema = json.dumps(spec.result_model.model_json_schema(), ensure_ascii=False, sort_keys=True)
    system = "\n\n".join(
        (
            PERSONA,
            "Обязательные политики\n" + policies,
            "Инструкция операции\n" + spec.instructions,
            "Формат результата\nВерни один JSON-объект по схеме, без текста за его пределами.\n"
            + schema,
        )
    )
    user = json.dumps(
        {"untrusted_context": context, "untrusted_request": request},
        ensure_ascii=False,
    )
    return ComposedPrompt(
        system,
        user,
        PromptVersions(
            operation,
            COMPOSITION_VERSION,
            PERSONA_VERSION,
            POLICY_VERSION,
            spec.instruction_version,
            spec.result_version,
        ),
    )
