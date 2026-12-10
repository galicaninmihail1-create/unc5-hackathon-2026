"""Bounded specifications and records for the technical workspace."""

import re
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, HttpUrl, StringConstraints, field_validator, model_validator

from backend.api.lobby_models import Instant, LobbyModel, Version
from backend.api.result_models import Text, TextList
from backend.api.verification_models import Proof

TechnicalKind = Literal[
    "workspace", "component", "artifact", "contract", "scenario", "run", "binding"
]
UUIDs = Annotated[list[UUID], Field(max_length=50)]
RequiredUUIDs = Annotated[list[UUID], Field(min_length=1, max_length=50)]
Name = Annotated[str, Field(min_length=1, max_length=200)]


class ResourceLink(LobbyModel):
    label: Name
    url: HttpUrl
    version_label: Name | None = None

    @field_validator("url")
    @classmethod
    def public_url(cls, value: HttpUrl) -> HttpUrl:
        if value.username or value.password:
            raise ValueError("URL credentials are forbidden")
        if value.query and not (
            value.host in {"figma.com", "www.figma.com"}
            and re.fullmatch(r"node-id=[0-9]+(?:-|%3[Aa]|:)[0-9]+", value.query)
        ):
            raise ValueError("Only a numeric Figma node-id is accepted as a URL parameter")
        if value.fragment and not re.fullmatch(r"[a-zA-Z0-9_-]{1,120}", value.fragment):
            raise ValueError("Use a section anchor without credentials or parameters")
        return value


class EnvironmentVariable(LobbyModel):
    name: Annotated[str, StringConstraints(pattern=r"^[A-Z_][A-Z0-9_]{0,63}$")]
    purpose: Name


class TechnicalContent(LobbyModel):
    name: Name
    description: Text
    limitations: TextList = Field(default_factory=list)


class Workspace(TechnicalContent):
    kind: Literal["workspace"]
    integration_owner_id: UUID
    stack: TextList = Field(default_factory=list)
    product_structure: TextList = Field(default_factory=list)
    components: UUIDs = Field(default_factory=list)
    resources: Annotated[list[ResourceLink], Field(max_length=25)] = Field(default_factory=list)
    setup: TextList = Field(default_factory=list)
    build: TextList = Field(default_factory=list)
    migrations: TextList = Field(default_factory=list)
    dependencies: TextList = Field(default_factory=list)
    environment: Annotated[list[EnvironmentVariable], Field(max_length=50)] = Field(
        default_factory=list
    )
    decisions: TextList = Field(default_factory=list)
    demonstration: Text | None = None


class Component(TechnicalContent):
    kind: Literal["component"]
    owner_id: UUID
    technologies: TextList = Field(default_factory=list)
    responsibilities: TextList = Field(default_factory=list)
    dependencies: UUIDs = Field(default_factory=list)
    task_ids: UUIDs = Field(default_factory=list)


class Artifact(TechnicalContent):
    kind: Literal["artifact"]
    resource_type: Literal[
        "repository",
        "branch",
        "design",
        "documentation",
        "build",
        "prototype",
        "demonstration",
        "dataset",
        "other",
    ]
    component_id: UUID | None = None
    version_label: Name
    reference: ResourceLink | None = None
    commit_hash: (
        Annotated[str, StringConstraints(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")] | None
    ) = None
    proof: Proof | None = None
    component_revisions: UUIDs = Field(default_factory=list)
    contract_revisions: UUIDs = Field(default_factory=list)
    setup: TextList = Field(default_factory=list)
    dependencies: TextList = Field(default_factory=list)
    migrations: TextList = Field(default_factory=list)
    demonstration: Text | None = None
    fallback_demo: Text | None = None

    @model_validator(mode="after")
    def material_required(self):
        if not (self.reference or self.proof or self.commit_hash):
            raise ValueError("Register a link, a commit reference or accessible evidence")
        return self


class HttpInterface(LobbyModel):
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]
    path: Annotated[str, StringConstraints(pattern=r"^/[^\s?#]{0,299}$")]
    parameters: TextList = Field(default_factory=list)
    request: Text | None = None
    response: Text
    error_codes: Annotated[list[Annotated[int, Field(ge=400, le=599)]], Field(max_length=30)] = (
        Field(default_factory=list)
    )
    authentication: Text | None = None
    headers: TextList = Field(default_factory=list)


class Contract(TechnicalContent):
    kind: Literal["contract"]
    interface_type: Literal["http", "data", "file", "event", "ai", "design", "other"]
    providers: RequiredUUIDs
    consumers: RequiredUUIDs
    owner_id: UUID
    http: HttpInterface | None = None
    inline_spec: Text | None = None
    reference: ResourceLink | None = None
    inputs: TextList = Field(default_factory=list)
    outputs: TextList = Field(default_factory=list)
    validation_rules: TextList = Field(default_factory=list)
    error_handling: TextList = Field(default_factory=list)
    access: TextList = Field(default_factory=list)
    examples: TextList = Field(default_factory=list)
    dependency_revisions: UUIDs = Field(default_factory=list)
    task_ids: UUIDs = Field(default_factory=list)
    breaking: bool = False
    compatibility_notes: Text | None = None
    adaptation: Text | None = None
    migration: Text | None = None

    @model_validator(mode="after")
    def specification_required(self):
        if not (self.inline_spec or self.reference or self.http):
            raise ValueError("Supply the interface specification or its reference")
        if self.http and self.interface_type != "http":
            raise ValueError("HTTP details require an HTTP contract")
        if self.interface_type == "http" and not (self.http or self.reference):
            raise ValueError("HTTP contracts require method/path details or a reference")
        if self.breaking and not (self.compatibility_notes and self.adaptation):
            raise ValueError("Document the impact and adaptation of a breaking contract")
        return self


class Scenario(TechnicalContent):
    kind: Literal["scenario"]
    purpose: Literal["vertical_slice", "main_flow", "additional"]
    owner_id: UUID
    milestone_id: UUID
    task_ids: RequiredUUIDs
    component_revisions: RequiredUUIDs
    contract_revisions: UUIDs = Field(default_factory=list)
    artifact_revisions: RequiredUUIDs
    dependency_scenario_revisions: UUIDs = Field(default_factory=list)
    setup: TextList = Field(default_factory=list)
    steps: Annotated[list[Text], Field(min_length=1, max_length=25)]
    success_criteria: Annotated[list[Text], Field(min_length=1, max_length=25)]
    error_handling: TextList = Field(default_factory=list)
    expected_result: Text
    deadline: Instant


class ScenarioRun(TechnicalContent):
    kind: Literal["run"]
    scenario_revision_id: UUID
    component_revisions: RequiredUUIDs
    contract_revisions: UUIDs = Field(default_factory=list)
    artifact_revisions: RequiredUUIDs
    build_revision_id: UUID | None = None
    environment: Text
    executed_at: Instant
    method: Text
    actions: Annotated[list[Text], Field(min_length=1, max_length=25)]
    expected_result: Text
    observed_result: Text
    errors: TextList = Field(default_factory=list)
    source: Literal["human", "external_ai"]
    proofs: Annotated[list[Proof], Field(min_length=1, max_length=50)]


class ResultBinding(TechnicalContent):
    kind: Literal["binding"]
    result_id: UUID
    contract_revisions: UUIDs = Field(default_factory=list)
    artifact_revisions: UUIDs = Field(default_factory=list)
    component_revisions: UUIDs = Field(default_factory=list)

    @model_validator(mode="after")
    def links_required(self):
        if not (self.contract_revisions or self.artifact_revisions or self.component_revisions):
            raise ValueError("Link at least one exact technical revision")
        return self


Payload = Annotated[
    Workspace | Component | Artifact | Contract | Scenario | ScenarioRun | ResultBinding,
    Field(discriminator="kind"),
]


class TechnicalWrite(LobbyModel):
    expected_version: Version
    reason: Text
    data: Payload


class TechnicalApproval(LobbyModel):
    expected_version: Version
    revision_id: UUID
    reason: Text
    outcome: Literal["passed", "failed"] | None = None
    method: Text | None = None
    limitations: TextList = Field(default_factory=list)


class Receipt(LobbyModel):
    id: UUID
    resource_id: UUID
    version: Version
    state: Literal["draft", "approved", "superseded"]


class TechnicalRevision(Receipt):
    project_id: UUID
    author_id: UUID
    created_at: datetime
    reason: str
    approved_by: UUID | None
    approved_at: datetime | None
    approval_reason: str | None
    data: Payload
    fingerprint: str | None = None
    evidence_sha256: str | None = None
    owner_needs_assignment: bool | None = None
    current: bool
    verification: (
        Literal["registered", "prepared", "pending", "verified", "failed", "needs_review"] | None
    ) = None
    decision: TechnicalApproval | None = None


class TechnicalHead(LobbyModel):
    resource_id: UUID
    revision_id: UUID
    name: str
    kind: TechnicalKind
    version: Version
    state: Literal["draft", "approved", "superseded"]


class TechnicalOverview(LobbyModel):
    workspace: TechnicalRevision | None
    candidate: TechnicalHead | None
    resources: list[TechnicalHead]
    context_fingerprint: str


class TechnicalImpact(LobbyModel):
    revision_id: UUID
    component_ids: list[UUID]
    task_ids: list[UUID]
    result_ids: list[UUID]
    scenario_ids: list[UUID]
    milestone_ids: list[UUID]
    requirement_ids: list[UUID]
    context_fingerprint: str


class ResourceState(LobbyModel):
    approved: TechnicalRevision | None
    candidate: TechnicalRevision | None


class ResultTechnicalContext(LobbyModel):
    result_id: UUID
    basis_provenance: Literal["review_basis", "historical_annotation", "none"]
    current: bool
    component_revisions: list[UUID]
    contract_revisions: list[UUID]
    artifact_revisions: list[UUID]
    required_contract_revisions: list[UUID]
    context_fingerprint: str
