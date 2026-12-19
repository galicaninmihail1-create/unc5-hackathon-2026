"""Opt-in live GigaChat worker for local HAKAI R08 demonstrations."""

import asyncio
import logging
import os
import signal
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.ai.case_analysis import MAX_CONTEXT, MAX_RESPONSE, AnalysisReply  # noqa: E402
from backend.ai.client import AIClientError, GigaChatClient  # noqa: E402
from backend.ai.hako_core import ComposedPrompt, compose_prompt  # noqa: E402
from backend.config import Settings  # noqa: E402
from backend.database.store import Database  # noqa: E402
from backend.services.errors import DomainError  # noqa: E402
from backend.services.hako_jobs import JobService  # noqa: E402
from backend.services.hako_worker import Worker  # noqa: E402

logger = logging.getLogger("live_hako_worker")


class _LiveDemoProvider:
    """Direct GigaChat adapter used only when explicitly launched for local demos."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def send(self, prompt: ComposedPrompt) -> AnalysisReply:
        try:
            client = GigaChatClient(
                timeout=self.settings.ai_timeout_seconds,
                model=self.settings.hako_model,
            )
            reply = await client.generate_reply(prompt.system, prompt.user, max_chars=MAX_RESPONSE)
        except AIClientError as exc:
            logger.warning("GigaChat error [%s]: %s", exc.code, exc)
            raise DomainError(exc.code, str(exc), exc.status) from None
        cleaned = GigaChatClient._clean_json_string(reply.text)
        logger.info(
            "GigaChat reply ok op=%s chars=%d tokens=%s",
            prompt.versions.operation,
            len(cleaned),
            reply.total_tokens,
        )
        return AnalysisReply(
            cleaned,
            reply.prompt_tokens,
            reply.completion_tokens,
            reply.total_tokens,
            invalid=reply.invalid,
        )

    def _prepare(self, operation: str, context: str, repair_code: str | None) -> ComposedPrompt:
        prompt = compose_prompt(operation, context=context, repair_code=repair_code)
        if len(prompt.system) + len(prompt.user) > MAX_CONTEXT:
            raise DomainError("ai_context_too_large", "Данные превышают бюджет анализа.", 413)
        return prompt

    async def analyze_case(self, context: str, repair_code: str | None) -> AnalysisReply:
        return await self.send(self._prepare("case_analysis", context, repair_code))

    async def analyze_launch(
        self, operation: str, context: str, repair_code: str | None
    ) -> AnalysisReply:
        return await self.send(self._prepare(operation, context, repair_code))


async def main() -> None:
    if os.getenv("HAKAI_LIVE_AI", "").strip().lower() not in {"1", "true", "yes"}:
        raise SystemExit("Set HAKAI_LIVE_AI=1 only for an isolated synthetic demo.")
    # This upstream demo adapter is not the production consent path.
    # Never point it at the standard local workspace or a team database.
    run = ROOT / "run"
    run.mkdir(exist_ok=True)
    os.environ["DATABASE_PATH"] = str(run / "live-demo.sqlite3")
    settings = Settings.from_env()
    if not settings.case_ai_available():
        raise SystemExit(
            "Live AI is disabled. Check .env: "
            "AI_DISABLED=false, HAKO_ENABLED=true, GIGACHAT_FREE_QUOTA_CONFIRMED=true."
        )
    database = Database(settings.database_path)
    await asyncio.to_thread(database.initialize)
    jobs = JobService(database, settings, offline_dialogue=True)
    provider = _LiveDemoProvider(settings)
    worker = Worker.for_local_provider(jobs, provider, offline_reply=provider.send)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(signum, stop.set)
        except NotImplementedError:
            try:
                signal.signal(signum, lambda *_args: loop.call_soon_threadsafe(stop.set))
            except (ValueError, OSError):
                pass
    logger.info(
        "Live Hako worker ready | db=%s | model=%s",
        settings.database_path,
        settings.hako_model,
    )
    await asyncio.gather(*(worker.serve(stop) for _ in range(settings.hako_concurrency)))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    asyncio.run(main())
