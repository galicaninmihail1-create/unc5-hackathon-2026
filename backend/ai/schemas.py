from pydantic import BaseModel, Field

# =====================================================================
# Общий контекст проекта (передается на каждом этапе)
# =====================================================================


class ProjectContext(BaseModel):
    """Базовый контекст проекта, передаваемый в ИИ-тренер на любом этапе."""

    project_name: str = Field(..., description="Название проекта")
    project_description: str = Field(..., description="Краткое описание проекта")
    team_members: list[str] = Field(
        default_factory=list, description="Список участников и их ролей"
    )
    previous_stages_summary: str | None = Field(
        default=None,
        description="Краткая сводка результатов предыдущих этапов (ИКР, исследования и т.д.)",
    )


# =====================================================================
# Этап 5.2: ИКР (Идеальный конечный результат)
# =====================================================================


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
    pros: list[str] = Field(default_factory=list, description="Преимущества решения")
    cons: list[str] = Field(
        default_factory=list,
        description="Слабые стороны, риски и ограничения решения",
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


# =====================================================================
# Этап 5.3: План продуктового исследования
# =====================================================================


class ResearchPlanRequest(BaseModel):
    """Входные данные для формирования плана продуктового исследования."""

    context: ProjectContext
    selected_idea: str = Field(
        ..., description="Выбранная идея продукта после этапа ИКР"
    )
    target_audience: str = Field(..., description="Целевая аудитория продукта")
    key_assumptions: list[str] = Field(
        default_factory=list,
        description="Ключевые предположения студентов, которые нужно проверить (если есть)",
    )


class ResearchHypothesis(BaseModel):
    """Одна продуктовая гипотеза и критерий её проверки."""

    hypothesis: str = Field(
        ...,
        description="Формулировка гипотезы (например: Мы верим, что [аудитория] испытывает [проблему]...)",
    )
    risk_level: str = Field(
        ..., description="Критичность гипотезы: Высокая, Средняя или Низкая"
    )
    validation_method: str = Field(
        ...,
        description="Рекомендуемый метод проверки (глубинное интервью, опрос, анализ конкурентов и т.д.)",
    )
    success_criteria: str = Field(
        ...,
        description="Конкретный критерий, при котором гипотеза считается подтвержденной",
    )


class ResearchPlanResponse(BaseModel):
    """План продуктового исследования от ИИ-тренера."""

    research_goals: list[str] = Field(
        ..., description="Главные цели проведения исследования"
    )
    hypotheses: list[ResearchHypothesis] = Field(
        ..., description="Список ключевых гипотез для проверки"
    )
    recommended_sample_size: str = Field(
        ...,
        description="Рекомендация по количеству респондентов и сегментам для интервью/опроса",
    )
    coach_explanation: str = Field(
        ...,
        description="Обучающее объяснение: почему выбраны именно эти гипотезы и как избежать типичных ошибок новичка",
    )
    clarifying_questions: list[str] = Field(
        default_factory=list,
        description="Уточняющие вопросы команде при нехватке вводных",
    )


# =====================================================================
# Этап 5.4: Проведение исследования (генерация вопросов + анализ ответов)
# =====================================================================


class InterviewQuestionsRequest(BaseModel):
    """Запрос на генерацию гайда интервью или анкеты опроса."""

    context: ProjectContext
    target_audience: str = Field(..., description="Портрет респондента")
    hypotheses_to_test: list[str] = Field(
        ..., description="Список гипотез, которые нужно проверить вопросами"
    )
    format_type: str = Field(
        default="интервью",
        description="Формат исследования: глубинное интервью или онлайн-опрос",
    )


class InterviewQuestionItem(BaseModel):
    """Один вопрос для исследования с пояснением цели."""

    question: str = Field(
        ...,
        description="Открытый, не наводящий вопрос для респондента (по правилам CustDev / Спроси маму)",
    )
    purpose: str = Field(
        ..., description="Какую гипотезу или инсайт помогает проверить этот вопрос"
    )
    bad_example_to_avoid: str = Field(
        default="",
        description="Пример плохого (наводящего) вопроса, который не стоит задавать",
    )


class InterviewQuestionsResponse(BaseModel):
    """Сгенерированный список вопросов для исследования."""

    intro_script: str = Field(
        ...,
        description="Краткое вступление для респондента перед началом беседы/опроса",
    )
    questions: list[InterviewQuestionItem] = Field(
        ..., description="Список проработанных вопросов (6-10 штук)"
    )
    coach_explanation: str = Field(
        ...,
        description="Обучающий разбор: как правильно задавать вопросы о прошлом опыте, а не о фантазиях о будущем",
    )


class ResearchAnalysisRequest(BaseModel):
    """Запрос на анализ реальных ответов, загруженных студентами."""

    context: ProjectContext
    hypotheses_tested: list[str] = Field(
        ..., description="Гипотезы, которые проверялись в ходе исследования"
    )
    raw_responses_text: str = Field(
        ...,
        description="Текст с ответами респондентов, заметками с интервью или выгрузкой опроса",
    )


class HypothesisVerdict(BaseModel):
    """Вердикт по конкретной гипотезе на основе фактических ответов."""

    hypothesis: str = Field(..., description="Формулировка проверяемой гипотезы")
    status: str = Field(
        ...,
        description="Статус строго по фактам: Подтверждена, Опровергнута или Недостаточно данных",
    )
    evidence: str = Field(
        ...,
        description="Конкретные факты или цитаты из загруженных ответов (без выдумывания)",
    )


class ResearchAnalysisResponse(BaseModel):
    """Анализ результатов пользовательского исследования."""

    respondents_count_detected: str = Field(
        ...,
        description="Сколько респондентов/ответов удалось определить из предоставленного текста",
    )
    key_insights: list[str] = Field(
        ..., description="Главные подтвержденные боли, паттерны и выводы"
    )
    hypotheses_verdicts: list[HypothesisVerdict] = Field(
        ..., description="Разбор каждой гипотезы на основе ответов"
    )
    contradictions_and_gaps: list[str] = Field(
        default_factory=list,
        description="Противоречия в ответах или пробелы, где данных не хватило для вывода",
    )
    coach_explanation: str = Field(
        ...,
        description="Обучающий комментарий: как интерпретировать полученные данные и что делать дальше",
    )


# =====================================================================
# Этап 5.5: Постановка целей по методу SMARTER
# =====================================================================


class SmarterGoalRequest(BaseModel):
    """Запрос на проверку и улучшение формулировки цели по SMARTER."""

    context: ProjectContext
    draft_goal: str = Field(
        ..., description="Черновая формулировка цели, написанная студентами"
    )
    timeframe: str | None = Field(
        default=None,
        description="Планируемый срок реализации проекта (например, 2 недели)",
    )


class SmarterCriterionCheck(BaseModel):
    """Оценка цели по одному из 7 критериев SMARTER."""

    criterion: str = Field(
        ...,
        description="Название критерия (Specific, Measurable, Achievable, Relevant, Time-bound, Evaluated, Reviewed)",
    )
    status: str = Field(
        ...,
        description="Статус проверки: Выполнен, Не выполнен или Недостаточно данных",
    )
    comment: str = Field(
        ...,
        description="Пояснение: что именно хорошо или чего не хватает по этому критерию",
    )


class SmarterGoalResponse(BaseModel):
    """Результат проверки и доработки цели по методу SMARTER."""

    criteria_breakdown: list[SmarterCriterionCheck] = Field(
        ...,
        description="Пошаговый разбор по всем 7 критериям SMARTER",
    )
    improved_goal: str = Field(
        ...,
        description="Улучшенная, четкая формулировка цели по SMARTER",
    )
    key_metrics: list[str] = Field(
        default_factory=list,
        description="Конкретные метрики для отслеживания достижения этой цели",
    )
    coach_explanation: str = Field(
        ...,
        description="Обучающее объяснение тренера: почему новая формулировка поможет команде в работе",
    )
    clarifying_questions: list[str] = Field(
        default_factory=list,
        description="Уточняющие вопросы, если в черновике не указаны сроки или ресурсы",
    )


class ProjectCanvasRequest(BaseModel):
    """Запрос на генерацию или проверку Project Canvas."""

    context: ProjectContext
    current_canvas_draft: str | None = Field(
        default=None,
        description="Текущие наброски разделов Project Canvas от студентов (если уже заполняли)",
    )


class ProjectCanvasResponse(BaseModel):
    """Заполненный и проверенный Project Canvas."""

    problem: str = Field(
        ...,
        description="1. Проблема: какую боль пользователя решаем",
    )
    target_audience: str = Field(
        ...,
        description="2. Целевая аудитория: ключевые сегменты пользователей",
    )
    value_proposition: str = Field(
        ...,
        description="3. Ценностное предложение: почему выберут именно наш продукт",
    )
    solution_mvp: str = Field(
        ...,
        description="4. Решение (MVP): ключевой функционал первой версии",
    )
    channels: str = Field(
        ...,
        description="5. Каналы привлечения и взаимодействия с пользователями",
    )
    key_metrics: str = Field(
        ...,
        description="6. Ключевые метрики успеха продукта",
    )
    resources_and_team: str = Field(
        ...,
        description="7. Необходимые ресурсы, технологии и роли в команде",
    )
    risks_and_constraints: str = Field(
        ...,
        description="8. Главные риски и ограничения (время, бюджет, данные)",
    )
    consistency_check: str = Field(
        ...,
        description="Проверка согласованности разделов: нет ли противоречий между проблемой, ЦА, MVP и метриками",
    )
    coach_explanation: str = Field(
        ...,
        description="Обучающее объяснение: как блоки Project Canvas связаны между собой",
    )
