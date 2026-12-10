"""Schemas for project settings, self-assessments and lobby state."""

from datetime import UTC, datetime
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)


class LobbyModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


Version = Annotated[int, Field(strict=True, ge=0)]
Label = Annotated[str, Field(min_length=1, max_length=200)]
ShortText = Annotated[str, Field(max_length=2000)]
Options = Annotated[list[Label], Field(max_length=25)]
Level = Literal["none", "beginner", "intermediate", "advanced"]
Component = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,39}$")]


def _iso_datetime(value: object) -> object:
    if isinstance(value, datetime) or isinstance(value, str) and "T" in value:
        return value
    raise ValueError("Укажите дату в ISO 8601 с часовым смещением.")


def _utc(value: datetime) -> datetime:
    try:
        return value.astimezone(UTC)
    except OverflowError as exc:
        raise ValueError("Дата выходит за допустимые границы UTC.") from exc


Instant = Annotated[AwareDatetime, BeforeValidator(_iso_datetime), AfterValidator(_utc)]


class EventDetails(LobbyModel):
    team_name: Label | None = None
    event_name: Label | None = None
    expected_participants: Annotated[int, Field(strict=True, ge=1, le=50)] | None = None
    starts_at: Instant | None = None
    submission_deadline: Instant | None = None
    defense_at: Instant | None = None
    timezone: Annotated[str, Field(min_length=1, max_length=100)] | None = None
    constraints: ShortText = ""
    post_submission_preparation: Literal["allowed", "forbidden", "unknown"] | None = None

    @property
    def availability_end(self) -> datetime | None:
        return max(
            (time for time in (self.submission_deadline, self.defense_at) if time is not None),
            default=None,
        )

    @field_validator("timezone")
    @classmethod
    def iana_timezone(cls, value: str | None) -> str | None:
        if value is not None:
            try:
                if value in {"localtime", "posixrules"} or value.startswith(("posix/", "right/")):
                    raise ValueError
                ZoneInfo(value)
            except (ZoneInfoNotFoundError, ValueError) as exc:
                raise ValueError("Укажите действительный часовой пояс IANA.") from exc
        return value

    @model_validator(mode="after")
    def check_window(self) -> "EventDetails":
        if self.starts_at and any(
            dt is not None and dt < self.starts_at
            for dt in (self.submission_deadline, self.defense_at)
        ):
            raise ValueError("Сдача и защита не могут быть раньше начала мероприятия.")
        return self

    def missing_fields(self) -> list[str]:
        required = (
            "team_name",
            "event_name",
            "expected_participants",
            "starts_at",
            "submission_deadline",
            "timezone",
        )
        return [field for field in required if getattr(self, field) is None]


class EventWrite(LobbyModel):
    expected_version: Version
    event: EventDetails


class Availability(LobbyModel):
    start: Instant
    end: Instant

    @model_validator(mode="after")
    def check_interval(self) -> "Availability":
        if self.start >= self.end:
            raise ValueError("Интервал должен заканчиваться после начала.")
        return self


class PlanningSkills(LobbyModel):
    hackathon_experience: Level | None = None
    technical_level: Level | None = None
    programming_languages: Options = Field(default_factory=list)
    development_tools: Options = Field(default_factory=list)
    design_tools: Options = Field(default_factory=list)
    analytical_skills: Options = Field(default_factory=list)
    research_skills: Options = Field(default_factory=list)
    presentation_skills: Options = Field(default_factory=list)
    organizational_skills: Options = Field(default_factory=list)
    ai_experience: Level | None = None
    preferred_directions: Options = Field(default_factory=list)
    learning_goals: Options = Field(default_factory=list)
    availability: Annotated[list[Availability], Field(max_length=30)] | None = None
    planning_constraints: ShortText = ""

    @field_validator("availability")
    @classmethod
    def validate_availability(
        cls, intervals: list[Availability] | None
    ) -> list[Availability] | None:
        if intervals is None:
            return None
        ordered = sorted(intervals, key=lambda part: part.start)
        if any(a.end > b.start for a, b in zip(ordered, ordered[1:], strict=False)):
            raise ValueError("Интервалы доступности не должны пересекаться.")
        return ordered

    def incompatible_availability(self, event: EventDetails) -> list[int]:
        return [
            index
            for index, part in enumerate(self.availability or [])
            if (event.starts_at and part.start < event.starts_at)
            or (event.availability_end and part.end > event.availability_end)
        ]

    def within_event(self, event: EventDetails) -> bool:
        return not self.incompatible_availability(event)

    def complete(self, event: EventDetails) -> bool:
        return (
            self.hackathon_experience is not None
            and self.technical_level is not None
            and self.ai_experience is not None
            and bool(self.preferred_directions)
            and self.availability is not None
            and self.within_event(event)
        )


class SkillProfile(PlanningSkills):
    private_constraints: ShortText = ""


class SkillWrite(LobbyModel):
    expected_version: Version
    data: SkillProfile


class OwnSkillProfile(LobbyModel):
    version: Version
    complete: bool
    incompatible_availability_indices: list[int]
    data: SkillProfile


class TeamSkillProfile(LobbyModel):
    membership_id: str
    version: Version
    complete: bool
    incompatible_availability_indices: list[int]
    data: PlanningSkills


class AvatarProfile(LobbyModel):
    body: Component = "base"
    color: Annotated[str, Field(pattern=r"^#[0-9a-fA-F]{6}$")] = "#A3B5A2"
    eyes: Component = "base"
    expression: Component = "neutral"
    accessory: Component | None = None


class AvatarWrite(LobbyModel):
    expected_version: Version
    data: AvatarProfile


class AvatarResponse(LobbyModel):
    version: Version
    data: AvatarProfile


class ConfirmTeam(LobbyModel):
    expected_version: Version
    reason: ShortText = ""
