"""GigaChat adapter used by the persistent Hako worker."""

from backend.ai.case_analysis import MAX_CONTEXT, MAX_RESPONSE, AnalysisReply
from backend.ai.hako_core import ComposedPrompt, compose_prompt
from backend.config import Settings
from backend.services.errors import DomainError


class GigaChatProvider:
    """Adapt the GigaChat client to the existing Backend contract."""

    def __init__(self, settings: Settings, client=None) -> None:
        self.settings = settings
        self.client = client

    def prepare_prompt(
        self, operation: str, context: str, repair_code: str | None
    ) -> ComposedPrompt:
        if not self.settings.case_ai_available():
            raise DomainError("ai_not_configured", "Анализ отключён.", 503)
        prompt = compose_prompt(operation, context=context, repair_code=repair_code)
        if len(prompt.system) + len(prompt.user) > MAX_CONTEXT:
            raise DomainError("ai_context_too_large", "Данные превышают бюджет анализа.", 413)
        return prompt

    async def analyze_case(self, context: str, repair_code: str | None) -> AnalysisReply:
        return await self.send_prompt(self.prepare_prompt("case_analysis", context, repair_code))

    async def analyze_launch(
        self,
        operation: str,
        context: str,
        repair_code: str | None,
    ) -> AnalysisReply:
        return await self.send_prompt(self.prepare_prompt(operation, context, repair_code))

    async def send_prompt(self, prompt: ComposedPrompt) -> AnalysisReply:
        if prompt.versions.operation == "conversation":
            raise DomainError("ai_unavailable", "Диалог недоступен у внешнего провайдера.", 503)
        from backend.ai.client import AIClientError, GigaChatClient

        try:
            client = self.client or GigaChatClient(
                timeout=self.settings.ai_timeout_seconds,
                model=self.settings.hako_model,
            )
            return await client.generate_reply(prompt.system, prompt.user, max_chars=MAX_RESPONSE)
        except AIClientError as exc:
            raise DomainError(exc.code, str(exc), exc.status) from None
