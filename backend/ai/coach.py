from backend.ai.client import AIClientError, GigaChatClient
from backend.ai.prompts import (
    IKR_SYSTEM_PROMPT,
    INTERVIEW_QUESTIONS_SYSTEM_PROMPT,
    PROJECT_CANVAS_SYSTEM_PROMPT,
    RESEARCH_ANALYSIS_SYSTEM_PROMPT,
    RESEARCH_PLAN_SYSTEM_PROMPT,
    SMARTER_SYSTEM_PROMPT,
)
from backend.ai.schemas import (
    IKRRequest,
    IKRResponse,
    InterviewQuestionsRequest,
    InterviewQuestionsResponse,
    ProjectCanvasRequest,
    ProjectCanvasResponse,
    ProjectContext,
    ResearchAnalysisRequest,
    ResearchAnalysisResponse,
    ResearchPlanRequest,
    ResearchPlanResponse,
    SmarterGoalRequest,
    SmarterGoalResponse,
)


class AICoachService:
    """Сервис ИИ-тренера, предоставляющий методы для всех этапов работы над проектом."""

    def __init__(self, client: GigaChatClient | None = None) -> None:
        self.client = client or GigaChatClient()

    @staticmethod
    def _format_context(context: ProjectContext) -> str:
        """Форматирует общий контекст проекта и сводку прошлых этапов для промпта."""
        team_info = (
            ", ".join(context.team_members)
            if context.team_members
            else "Не указана"
        )
        previous_summary = (
            f"Сводка результатов предыдущих этапов:\n{context.previous_stages_summary}\n"
            if context.previous_stages_summary
            else ""
        )
        return (
            f"Название проекта: {context.project_name}\n"
            f"Описание проекта: {context.project_description}\n"
            f"Состав команды: {team_info}\n"
            f"{previous_summary}"
        )

    async def process_ikr(self, request: IKRRequest) -> IKRResponse:
        """Этап 5.2: Формирование идеи продукта с помощью методики ИКР."""
        student_idea_block = (
            f"Исходная идея студентов (нужно обязательно разобрать первым вариантом): "
            f"{request.student_idea}\n"
            if request.student_idea
            else "Своей готовой идеи у студентов пока нет.\n"
        )

        user_prompt = (
            f"{self._format_context(request.context)}\n"
            f"Исходная проблема: {request.initial_problem}\n"
            f"Предполагаемая целевая аудитория: {request.target_audience}\n"
            f"{student_idea_block}"
        )

        return await self.client.generate_structured(
            system_prompt=IKR_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            response_schema=IKRResponse,
            temperature=0.4,
        )

    async def create_research_plan(
        self, request: ResearchPlanRequest
    ) -> ResearchPlanResponse:
        """Этап 5.3: Формирование плана продуктового исследования и гипотез."""
        assumptions_block = (
            "Предположения студентов для проверки:\n- "
            + "\n- ".join(request.key_assumptions)
            if request.key_assumptions
            else "Студенты пока не сформулировали свои предположения."
        )

        user_prompt = (
            f"{self._format_context(request.context)}\n"
            f"Выбранная идея продукта: {request.selected_idea}\n"
            f"Целевая аудитория: {request.target_audience}\n"
            f"{assumptions_block}\n"
        )

        return await self.client.generate_structured(
            system_prompt=RESEARCH_PLAN_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            response_schema=ResearchPlanResponse,
            temperature=0.35,
        )

    async def generate_interview_questions(
        self, request: InterviewQuestionsRequest
    ) -> InterviewQuestionsResponse:
        """Этап 5.4 (часть 1): Генерация вопросов для интервью или опроса."""
        hypotheses_list = "\n- ".join(request.hypotheses_to_test)

        user_prompt = (
            f"{self._format_context(request.context)}\n"
            f"Формат исследования: {request.format_type}\n"
            f"Портрет респондента (ЦА): {request.target_audience}\n"
            f"Проверяемые гипотезы:\n- {hypotheses_list}\n"
        )

        return await self.client.generate_structured(
            system_prompt=INTERVIEW_QUESTIONS_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            response_schema=InterviewQuestionsResponse,
            temperature=0.4,
        )

    async def analyze_research_results(
        self, request: ResearchAnalysisRequest
    ) -> ResearchAnalysisResponse:
        """Этап 5.4 (часть 2): Анализ фактических ответов респондентов."""
        hypotheses_list = "\n- ".join(request.hypotheses_tested)

        user_prompt = (
            f"{self._format_context(request.context)}\n"
            f"Проверяемые гипотезы:\n- {hypotheses_list}\n\n"
            f"Загруженные ответы респондентов:\n"
            f"--- НАЧАЛО ДАННЫХ ---\n"
            f"{request.raw_responses_text}\n"
            f"--- КОНЕЦ ДАННЫХ ---\n"
        )

        return await self.client.generate_structured(
            system_prompt=RESEARCH_ANALYSIS_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            response_schema=ResearchAnalysisResponse,
            temperature=0.2,
        )

    async def evaluate_smarter_goal(
        self, request: SmarterGoalRequest
    ) -> SmarterGoalResponse:
        """Этап 5.5: Проверка и доработка цели проекта по методу SMARTER."""
        timeframe_info = (
            f"Планируемый срок: {request.timeframe}\n"
            if request.timeframe
            else "Срок реализации отдельно не указан.\n"
        )

        user_prompt = (
            f"{self._format_context(request.context)}\n"
            f"Черновик цели студентов: {request.draft_goal}\n"
            f"{timeframe_info}"
        )

        return await self.client.generate_structured(
            system_prompt=SMARTER_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            response_schema=SmarterGoalResponse,
            temperature=0.3,
        )

    async def build_project_canvas(
        self, request: ProjectCanvasRequest
    ) -> ProjectCanvasResponse:
        """Этап 5.6: Заполнение и проверка согласованности Project Canvas."""
        draft_block = (
            f"Текущий черновик Project Canvas от студентов:\n"
            f"{request.current_canvas_draft}\n"
            if request.current_canvas_draft
            else "Студенты еще не заполняли черновик Project Canvas — сформируй его на основе контекста проекта.\n"
        )

        user_prompt = (
            f"{self._format_context(request.context)}\n"
            f"{draft_block}"
        )

        return await self.client.generate_structured(
            system_prompt=PROJECT_CANVAS_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            response_schema=ProjectCanvasResponse,
            temperature=0.35,
        )


_default_coach: AICoachService | None = None


def get_ai_coach() -> AICoachService:
    """Возвращает инициализированный экземпляр AICoachService."""
    global _default_coach
    if _default_coach is None:
        _default_coach = AICoachService()
    return _default_coach


async def generate_ikr_analysis(request: IKRRequest) -> IKRResponse:
    """Этап 5.2: Генерация и анализ идеи по ИКР."""
    return await get_ai_coach().process_ikr(request)


async def generate_research_plan(
    request: ResearchPlanRequest,
) -> ResearchPlanResponse:
    """Этап 5.3: Генерация плана продуктового исследования."""
    return await get_ai_coach().create_research_plan(request)


async def generate_interview_questions(
    request: InterviewQuestionsRequest,
) -> InterviewQuestionsResponse:
    """Этап 5.4 (часть 1): Генерация вопросов для интервью/опроса."""
    return await get_ai_coach().generate_interview_questions(request)


async def analyze_research_results(
    request: ResearchAnalysisRequest,
) -> ResearchAnalysisResponse:
    """Этап 5.4 (часть 2): Анализ загруженных ответов пользователей."""
    return await get_ai_coach().analyze_research_results(request)


async def evaluate_smarter_goal(
    request: SmarterGoalRequest,
) -> SmarterGoalResponse:
    """Этап 5.5: Проверка и улучшение цели по методу SMARTER."""
    return await get_ai_coach().evaluate_smarter_goal(request)


async def build_project_canvas(
    request: ProjectCanvasRequest,
) -> ProjectCanvasResponse:
    """Этап 5.6: Формирование и аудит Project Canvas."""
    return await get_ai_coach().build_project_canvas(request)


__all__ = [
    "AIClientError",
    "AICoachService",
    "analyze_research_results",
    "build_project_canvas",
    "evaluate_smarter_goal",
    "generate_ikr_analysis",
    "generate_interview_questions",
    "generate_research_plan",
    "get_ai_coach",
]