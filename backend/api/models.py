"""Version 1 contracts shared by HTTP, services and the AI integration."""

import re
from datetime import date, datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator
from pydantic.json_schema import SkipJsonSchema

from backend.api.lobby_models import EventDetails, Version

Title = Annotated[str, Field(min_length=1, max_length=200)]
Text = Annotated[str, Field(max_length=10000)]
Identifier = Annotated[str, Field(min_length=1, max_length=100)]
TextList = Annotated[list[Title], Field(max_length=100)]
# PATCH uses an internal None default for omitted fields. Explicit null is rejected.
Omitted = SkipJsonSchema[None]


def parse_calendar_date(value: object) -> date:
    if type(value) is date:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        return date.fromisoformat(value)
    raise ValueError("Укажите дату в формате YYYY-MM-DD")


CalendarDate = Annotated[date, BeforeValidator(parse_calendar_date)]


def _confirm(value: object) -> bool:
    # Pydantic Literal[True] also accepts 1 through Python equality.
    if value is not True:
        raise ValueError("Требуется явное подтверждение.")
    return True


ExplicitConfirmation = Annotated[Literal[True], BeforeValidator(_confirm)]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class TeamMember(Model):
    name: Title
    role: Title


Team = Annotated[list[TeamMember], Field(max_length=50)]


class ProjectCreate(Model):
    # Stored in the existing project JSON. Old records use harbor without migration.
    world_id: Literal["harbor", "garden", "observatory"] = "harbor"
    event: EventDetails = Field(default_factory=EventDetails)
    name: Title
    description: Text = ""
    team: Team = Field(default_factory=list)


class ProjectUpdate(Model):
    name: Title | Omitted = None
    description: Text | Omitted = None
    team: Team | Omitted = None

    @model_validator(mode="after")
    def reject_nulls(self) -> "ProjectUpdate":
        if any(getattr(self, name) is None for name in self.model_fields_set):
            raise ValueError("Переданные поля не могут быть null")
        return self


class Project(ProjectCreate):
    project_kind: Literal["own"] | None = Field(default=None, exclude=True)
    event_version: Version = 0
    id: str
    created_at: datetime
    updated_at: datetime


class ArtifactKind(StrEnum):
    IDEA = "idea"
    RESEARCH_PLAN = "research_plan"
    USER_RESEARCH = "user_research"
    SMARTER = "smarter"
    CANVAS = "canvas"
    STORY_MAP = "story_map"


class Idea(Model):
    problem: Text = ""
    target_audience: Text = ""
    ideal_result: Text = ""
    solutions: TextList = Field(default_factory=list)
    advantages: TextList = Field(default_factory=list)
    disadvantages: TextList = Field(default_factory=list)
    selected_idea: Text = ""
    value: Text = ""


class Hypothesis(Model):
    statement: Title
    validation_criteria: Text = ""
    status: Literal["unverified", "confirmed", "rejected"] = "unverified"
    evidence: Text = ""

    @model_validator(mode="after")
    def require_evidence(self) -> "Hypothesis":
        if self.status != "unverified" and not self.evidence:
            raise ValueError("Для подтверждения или отклонения гипотезы нужны данные")
        return self


class ResearchPlan(Model):
    objectives: TextList = Field(default_factory=list)
    hypotheses: list[Hypothesis] = Field(default_factory=list, max_length=100)
    target_audience: Text = ""
    methods: TextList = Field(default_factory=list)
    steps: TextList = Field(default_factory=list)


class ResearchObservation(Model):
    method: Literal["interview", "survey", "observation", "other"]
    source: Title
    findings: Annotated[str, Field(min_length=1, max_length=10000)]
    recorded_on: CalendarDate | None = None


class UserResearch(Model):
    interview_questions: TextList = Field(default_factory=list)
    survey_questions: TextList = Field(default_factory=list)
    observations: list[ResearchObservation] = Field(default_factory=list, max_length=200)
    needs: TextList = Field(default_factory=list)
    problems: TextList = Field(default_factory=list)
    conclusions: Text = ""

    @model_validator(mode="after")
    def conclusions_need_data(self) -> "UserResearch":
        if (self.needs or self.problems or self.conclusions) and not self.observations:
            raise ValueError("Сначала внесите реальные результаты исследования")
        return self


class Goal(Model):
    title: Title
    specific: Text = ""
    measurable: Text = ""
    achievable: Text = ""
    relevant: Text = ""
    time_bound: CalendarDate | None = None
    evaluate: Text = ""
    revise: Text = ""


class Smarter(Model):
    goals: list[Goal] = Field(default_factory=list, max_length=100)


class Canvas(Model):
    problem: Text = ""
    target_audience: Text = ""
    solution: Text = ""
    value: Text = ""
    goals: TextList = Field(default_factory=list)
    resources: TextList = Field(default_factory=list)
    constraints: TextList = Field(default_factory=list)
    risks: TextList = Field(default_factory=list)
    success_criteria: TextList = Field(default_factory=list)


class UserStory(Model):
    id: Identifier
    role: Title
    action: Title
    benefit: Title
    priority: Literal["low", "medium", "high", "critical"] = "medium"
    acceptance_criteria: TextList = Field(default_factory=list)


class StoryActivity(Model):
    name: Title
    stories: list[UserStory] = Field(default_factory=list, max_length=100)


class StoryMap(Model):
    activities: list[StoryActivity] = Field(default_factory=list, max_length=50)

    @model_validator(mode="after")
    def unique_ids(self) -> "StoryMap":
        ids = [story.id for activity in self.activities for story in activity.stories]
        if len(ids) != len(set(ids)):
            raise ValueError("Идентификаторы историй должны быть уникальны")
        return self


ARTIFACT_MODELS: dict[ArtifactKind, type[Model]] = {
    ArtifactKind.IDEA: Idea,
    ArtifactKind.RESEARCH_PLAN: ResearchPlan,
    ArtifactKind.USER_RESEARCH: UserResearch,
    ArtifactKind.SMARTER: Smarter,
    ArtifactKind.CANVAS: Canvas,
    ArtifactKind.STORY_MAP: StoryMap,
}
ArtifactData = Idea | ResearchPlan | UserResearch | Smarter | Canvas | StoryMap


class ArtifactWrite(Model):
    data: dict
    expected_version: Annotated[int, Field(ge=0, strict=True)]


class Artifact(Model):
    project_id: str
    kind: ArtifactKind
    data: ArtifactData
    version: int
    updated_at: datetime


class TaskStatus(StrEnum):
    TODO = "todo"
    IN_PROGRESS = "in_progress"
    REVIEW = "review"
    DONE = "done"


class TaskCreate(Model):
    assignee_membership_id: Identifier | None = None
    title: Title
    description: Text = ""
    priority: Literal["low", "medium", "high", "critical"] = "medium"
    status: TaskStatus = TaskStatus.TODO
    assignee: Title | None = None
    acceptance_criteria: TextList = Field(default_factory=list)
    story_id: Identifier | None = None


class TaskUpdate(Model):
    title: Title | Omitted = None
    description: Text | Omitted = None
    priority: Literal["low", "medium", "high", "critical"] | Omitted = None
    status: TaskStatus | Omitted = None
    assignee: Title | None = None
    acceptance_criteria: TextList | Omitted = None

    @model_validator(mode="after")
    def reject_nulls(self) -> "TaskUpdate":
        for field in self.model_fields_set - {"assignee"}:
            if getattr(self, field) is None:
                raise ValueError(f"{field} не может быть null")
        return self


class TaskAssignmentWrite(Model):
    expected_version: Version
    assignee_membership_id: Identifier | None


class Task(TaskCreate):
    assignment_version: Version = 0
    needs_assignment: bool = True
    id: str
    project_id: str
    sprint_id: str | None = None
    created_at: datetime
    updated_at: datetime


class AgentInstruction(Model):
    task_id: Identifier
    prompt: Annotated[str, Field(min_length=1, max_length=10000)]
    input_data: Text = ""
    constraints: TextList = Field(default_factory=list)
    expected_result: Title
    verification: TextList = Field(min_length=1, max_length=100)


class TaskProgress(Model):
    total: int
    done: int
    unfinished: int
    completion_percent: float | None
    by_status: dict[TaskStatus, int]


class SprintCreate(Model):
    name: Title
    goal: Annotated[str, Field(min_length=1, max_length=10000)]
    start_date: CalendarDate
    end_date: CalendarDate
    task_ids: list[Identifier] = Field(default_factory=list, max_length=200)
    expected_results: TextList = Field(default_factory=list)
    agent_instructions: list[AgentInstruction] = Field(default_factory=list, max_length=200)

    @model_validator(mode="after")
    def check_plan(self) -> "SprintCreate":
        if self.end_date < self.start_date:
            raise ValueError("Дата окончания раньше начала спринта")
        if len(self.task_ids) != len(set(self.task_ids)):
            raise ValueError("Задачи спринта не должны повторяться")
        ids = [instruction.task_id for instruction in self.agent_instructions]
        if len(ids) != len(set(ids)) or not set(ids).issubset(self.task_ids):
            raise ValueError("Инструкции агентов должны ссылаться на разные задачи спринта")
        return self


class Sprint(SprintCreate):
    id: str
    project_id: str
    status: Literal["planned", "active", "completed"] = "planned"
    result: TaskProgress | None = None
    created_at: datetime
    updated_at: datetime


class SprintTransition(Model):
    status: Literal["active", "completed"]


class CeremonyKind(StrEnum):
    DAILY = "daily"
    DEMO = "demo"
    RETRO = "retro"


class Daily(Model):
    member: Title
    completed: TextList = Field(default_factory=list)
    planned: TextList = Field(default_factory=list)
    blockers: TextList = Field(default_factory=list)


class Demo(Model):
    delivered: TextList = Field(default_factory=list)
    acceptance_checks: TextList = Field(default_factory=list)
    demonstration_plan: TextList = Field(default_factory=list)
    feedback: TextList = Field(default_factory=list)


class Retro(Model):
    successes: TextList = Field(default_factory=list)
    problems: TextList = Field(default_factory=list)
    root_causes: TextList = Field(default_factory=list)
    actions: TextList = Field(default_factory=list)


CEREMONY_MODELS: dict[CeremonyKind, type[Model]] = {
    CeremonyKind.DAILY: Daily,
    CeremonyKind.DEMO: Demo,
    CeremonyKind.RETRO: Retro,
}


class CeremonyWrite(Model):
    sprint_id: Identifier
    occurred_on: CalendarDate
    data: dict


class Ceremony(CeremonyWrite):
    id: str
    project_id: str
    kind: CeremonyKind
    created_at: datetime


class CoachMode(StrEnum):
    IDEA = "idea"
    RESEARCH_PLAN = "research_plan"
    USER_RESEARCH = "user_research"
    SMARTER = "smarter"
    CANVAS = "canvas"
    STORY_MAP = "story_map"
    BACKLOG = "backlog"
    SPRINT = "sprint"
    DAILY = "daily"
    DEMO = "demo"
    RETRO = "retro"
    PROGRESS = "progress"


class CoachRequest(Model):
    mode: CoachMode
    message: Annotated[str, Field(min_length=1, max_length=10000)]


class CoachAdvice(Model):
    summary: Annotated[str, Field(min_length=1, max_length=10000)]
    recommendations: TextList = Field(default_factory=list)
    questions: TextList = Field(default_factory=list)
    warnings: TextList = Field(default_factory=list)
    draft: dict | None = None


class CoachReply(Model):
    base_version: int | None = None
    id: str
    project_id: str
    mode: CoachMode
    message: str
    advice: CoachAdvice
    created_at: datetime


class SprintProgress(TaskProgress):
    sprint_id: str


class Progress(TaskProgress):
    project_id: str
    current_sprint: SprintProgress | None
    blockers: list[str]
    saved_artifacts: list[ArtifactKind]
    missing_data: list[str]


class BacklogGeneration(Model):
    created: list[Task]


class ErrorDetail(Model):
    location: list[str | int]
    message: str
    type: str


class ErrorMessage(Model):
    code: str
    message: str
    details: list[ErrorDetail] | None = None


class ErrorResponse(Model):
    error: ErrorMessage
