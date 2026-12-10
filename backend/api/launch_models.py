"""Typed inputs for versioned project launch decisions."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.api.coverage_models import AcceptedGapIDs, CoverageGaps
from backend.api.lobby_models import Version

Phase = Literal["preliminary", "refined"]
Kind = Literal["roles", "concepts", "passport"]
Operation = Literal["role_suggestion", "concept_generation", "role_refinement"]
Text = Annotated[str, Field(min_length=1, max_length=1000)]
Name = Annotated[str, Field(min_length=1, max_length=120)]
Notes = Annotated[list[Text], Field(max_length=25)]
Names = Annotated[list[Name], Field(max_length=20)]
Ids = Annotated[list[UUID], Field(max_length=100)]
BasisField = Literal[
    "hackathon_experience",
    "technical_level",
    "programming_languages",
    "development_tools",
    "design_tools",
    "analytical_skills",
    "research_skills",
    "presentation_skills",
    "organizational_skills",
    "ai_experience",
    "preferred_directions",
    "learning_goals",
    "availability",
]


class LaunchModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Assignment(LaunchModel):
    membership_id: UUID
    primary: Name
    additional: Names = Field(default_factory=list)
    responsibilities: Annotated[Notes, Field(min_length=1)]
    deliverables: Annotated[Notes, Field(min_length=1)]
    required_skills: Names = Field(default_factory=list)
    requirement_ids: Ids = Field(default_factory=list)
    rationale: Text
    evidence_fields: Annotated[list[BasisField], Field(max_length=12)] = Field(default_factory=list)
    risks: Notes = Field(default_factory=list)


class RolesContent(LaunchModel):
    assignments: Annotated[list[Assignment], Field(min_length=1, max_length=50)]
    gaps: Notes = Field(default_factory=list)


class RolesWrite(RolesContent):
    expected_version: Version
    phase: Phase


class Coverage(LaunchModel):
    requirement_id: UUID
    approach: Text
    verification: Text


class Hypothesis(LaunchModel):
    statement: Text
    check: Text


class Feature(LaunchModel):
    name: Name
    requirement_ids: Ids = Field(default_factory=list)
    goal: Text | None = None
    verification: Text

    @model_validator(mode="after")
    def require_basis(self) -> "Feature":
        if not self.requirement_ids and not self.goal:
            raise ValueError("У функции MVP должна быть цель или связанное требование.")
        return self


class Concept(LaunchModel):
    name: Name
    idea: Text
    problem: Text
    audience: Text
    solution: Text
    value: Text
    scenario: Text
    mvp: Annotated[list[Feature], Field(min_length=1, max_length=25)]
    additional: Notes = Field(default_factory=list)
    distinctions: Notes = Field(default_factory=list)
    coverage: Annotated[list[Coverage], Field(max_length=100)] = Field(default_factory=list)
    coverage_gaps: CoverageGaps = Field(default_factory=list)
    competencies: Names = Field(default_factory=list)
    technologies: Names = Field(default_factory=list)
    constraints: Notes = Field(default_factory=list)
    risks: Notes = Field(default_factory=list)
    assumptions: Annotated[list[Hypothesis], Field(max_length=25)] = Field(default_factory=list)
    questions: Notes = Field(default_factory=list)
    complexity: Literal["low", "medium", "high", "unknown"]
    time_rationale: Text
    critique: Text


class ManualConcept(Concept):
    id: UUID | None = None


class ConceptsWrite(LaunchModel):
    expected_version: Version
    concepts: Annotated[list[ManualConcept], Field(min_length=1, max_length=15)]


class ConceptsProposal(LaunchModel):
    concepts: Annotated[list[Concept], Field(min_length=1, max_length=3)]
    limited_alternatives_reason: Text | None = None

    @model_validator(mode="after")
    def justify_one(self) -> "ConceptsProposal":
        if len(self.concepts) == 1 and not self.limited_alternatives_reason:
            raise ValueError("Укажите основание для единственной альтернативы.")
        return self


class Decision(LaunchModel):
    expected_version: Version
    reason: Text


class ConceptDecision(Decision):
    accepted_gap_ids: AcceptedGapIDs = Field(default_factory=list)


class Criterion(LaunchModel):
    requirement_id: UUID | None = None
    goal: Text | None = None
    check: Text

    @model_validator(mode="after")
    def reference(self) -> "Criterion":
        if (self.requirement_id is None) == (self.goal is None):
            raise ValueError("Укажите либо требование, либо цель.")
        return self


class PassportDetails(LaunchModel):
    success_criteria: Annotated[list[Criterion], Field(min_length=1, max_length=100)]
    delivery_format: Text
    excluded_features: Notes = Field(default_factory=list)
    evidence_limits: Notes = Field(default_factory=list)


class PassportWrite(PassportDetails):
    expected_version: Version


class Feedback(Decision):
    kind: Literal["accept", "alternative", "combine", "experience_gap"]
