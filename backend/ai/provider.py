"""GigaChat adapter used by the persistent Hako worker."""

from backend.ai.case_analysis import MAX_CONTEXT, MAX_RESPONSE, AnalysisReply
from backend.ai.hako_core import compose_prompt
from backend.config import Settings
from backend.services.errors import DomainError


class GigaChatProvider:
    """Adapt the GigaChat client to the existing Backend contract."""

    def __init__(self, settings: Settings, client=None) -> None:
        self.settings = settings
        self.client = client

    async def analyze_case(self, context: str, repair_code: str | None) -> AnalysisReply:
        prompt = compose_prompt("case_analysis", context=context, repair_code=repair_code)
        return await self._structured_reply(prompt.system, prompt.user)

    async def analyze_launch(
        self,
        operation: str,
        context: str,
        repair_code: str | None,
    ) -> AnalysisReply:
        prompt = compose_prompt(operation, context=context, repair_code=repair_code)
        return await self._structured_reply(prompt.system, prompt.user)

    async def _structured_reply(self, system: str, context: str) -> AnalysisReply:
        from backend.ai.client import AIClientError, GigaChatClient

        if not self.settings.case_ai_available():
            raise DomainError("ai_not_configured", "Анализ отключён.", 503)
        if len(system) + len(context) > MAX_CONTEXT:
            raise DomainError("ai_context_too_large", "Данные превышают бюджет анализа.", 413)
        try:
            client = self.client or GigaChatClient(
                timeout=self.settings.ai_timeout_seconds,
                model=self.settings.hako_model,
            )
            return await client.generate_reply(system, context, max_chars=MAX_RESPONSE)
        except AIClientError as exc:
            raise DomainError(exc.code, str(exc), exc.status) from None
