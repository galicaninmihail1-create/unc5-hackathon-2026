from pydantic import BaseModel, Field


class ProjectContext(BaseModel):
    """Базовый контекст проекта, передаваемый в ИИ-тренер на любом этапе."""

    project_name: str = Field(..., description="Название проекта")
    project_description: str = Field(..., description="Краткое описание проекта")
    team_members: list[str] = Field(
        default_factory=list, description="Список участников и их ролей"
    )


class IKRRequest(BaseModel):
    """Входные данные от студента для генерации и анализа идеи по ИКР."""

    context: ProjectContext
    initial_problem: str = Field(
        ..., description="Описание исходной проблемы, которую хотят решить студенты"
    )
    target_audience: str = Field(
        ..., description="Предполагаемая целевая аудитория"
    )
    student_idea: str | None = Field(
        default=None,
        description="Своя идея студента, если она уже есть (необязательно)",
    )


class IdeaVariant(BaseModel):
    """Один из сгенерированных вариантов решения проблемы."""

    title: str = Field(..., description="Краткое название идеи")
    description: str = Field(..., description="Суть предлагаемого решения")
    value_proposition: str = Field(
        ..., description="Какую конкретную ценность получает пользователь"
    )
    pros: list[str] = Field(..., description="Преимущества решения")
    cons: list[str] = Field(
        ..., description="Слабые стороны, риски и ограничения решения"
    )


class IKRResponse(BaseModel):
    """Структурированный ответ ИИ-тренера по модулю ИКР."""

    ideal_final_result: str = Field(
        ...,
        description="Сформулированный Идеальный Конечный Результат (ИКР)",
    )
    problem_analysis: str = Field(
        ...,
        description="Разбор исходной проблемы и целевой аудитории: что сформулировано хорошо, а чего не хватает",
    )
    idea_variants: list[IdeaVariant] = Field(
        ...,
        description="2-3 конкретных варианта решения проблемы",
    )
    coach_explanation: str = Field(
        ...,
        description="Обучающее объяснение тренера: как был применен метод ИКР и почему предложены именно эти идеи",
    )
    clarifying_questions: list[str] = Field(
        default_factory=list,
        description="Уточняющие вопросы студентам, если вводных данных недостаточно",
    )