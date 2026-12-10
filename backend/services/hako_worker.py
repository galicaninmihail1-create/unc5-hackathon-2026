"""Run a persistent Hako queue consumer with python -m backend.services.hako_worker."""

import asyncio
import logging
import signal
import sqlite3
from collections.abc import Awaitable, Callable
from functools import partial

from backend.ai.case_analysis import (
    AnalysisProvider,
    AnalysisReply,
    InvalidAnalysis,
    validate_analysis,
)
from backend.ai.launch_analysis import validate_launch
from backend.ai.provider import GigaChatProvider
from backend.config import Settings
from backend.database.store import Database
from backend.services.errors import DomainError
from backend.services.hako_jobs import SAFE_ERRORS, JobService, PreparedContext

logger = logging.getLogger(__name__)


class Worker:
    def __init__(self, jobs: JobService, provider: AnalysisProvider) -> None:
        self.jobs, self.provider = jobs, provider

    async def once(self) -> bool:
        claimed = await asyncio.to_thread(self.jobs.claim)
        if claimed is None:
            return False
        await self.run(*claimed)
        return True

    def _prepare_reply(
        self, prepared: PreparedContext, repair_code: str | None
    ) -> Callable[[], Awaitable[AnalysisReply]]:
        provider = self.provider
        if isinstance(provider, GigaChatProvider):
            prompt = provider.prepare_prompt(prepared.operation, prepared.text, repair_code)
            return partial(provider.send_prompt, prompt)

        async def send() -> AnalysisReply:
            if prepared.operation == "case_analysis":
                return await provider.analyze_case(prepared.text, repair_code)
            return await provider.analyze_launch(prepared.operation, prepared.text, repair_code)

        return send

    async def run(self, job: str, token: str) -> None:
        try:
            prepared = await asyncio.to_thread(self.jobs.context, job, token)
        except DomainError as exc:
            await asyncio.to_thread(self.jobs.complete, job, token, error=exc.code)
            return
        if prepared is None:
            return
        case = prepared.validation
        repair_code = None
        for repair in (False, True):
            try:
                send = self._prepare_reply(prepared, repair_code)
            except DomainError as exc:
                await asyncio.to_thread(
                    self.jobs.complete, job, token, error=exc.code, prepared=prepared
                )
                return
            reserved = await asyncio.to_thread(
                self.jobs.reserve, job, token, repair, prepared=prepared
            )
            if reserved is None:
                return
            if not await asyncio.to_thread(
                self.jobs.authorize_dispatch, job, token, reserved, prepared, repair=repair
            ):
                return
            try:
                async with asyncio.timeout(self.jobs.timeout):
                    reply = await send()
            except TimeoutError:
                await self._failure(job, token, reserved, "ai_timeout", repair, prepared)
                return
            except DomainError as error:
                code = error.code if error.code in SAFE_ERRORS else "ai_unavailable"
                await self._failure(job, token, reserved, code, repair, prepared)
                return
            except Exception:
                await self._failure(job, token, reserved, "ai_unavailable", repair, prepared)
                return
            try:
                result, notes = (
                    validate_analysis(reply, case, prepared.project_id)
                    if prepared.operation == "case_analysis"
                    else validate_launch(reply, case)
                )
            except InvalidAnalysis as error:
                repair_code = str(error)
                await asyncio.to_thread(self.jobs.usage, reserved, reply, repair_code)
                if repair:
                    await asyncio.to_thread(
                        self.jobs.complete,
                        job,
                        token,
                        error="ai_response_invalid",
                        notes=[repair_code],
                        prepared=prepared,
                    )
            else:
                await asyncio.to_thread(self.jobs.usage, reserved, reply, "received")
                await asyncio.to_thread(
                    self.jobs.complete, job, token, result=result, notes=notes, prepared=prepared
                )
                return

    async def _failure(
        self, job: str, token: str, call: str, error: str, repair: bool, prepared: PreparedContext
    ) -> None:
        await asyncio.to_thread(self.jobs.usage, call, None, error)
        notes = ["repair_failed", error] if repair else None
        await asyncio.to_thread(
            self.jobs.complete,
            job,
            token,
            error=error,
            retry=not repair,
            notes=notes,
            prepared=prepared,
        )

    async def serve(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                if await self.once():
                    continue
            except sqlite3.OperationalError:
                logger.warning("Hako queue database unavailable")
            try:
                await asyncio.wait_for(stop.wait(), timeout=0.5)
            except TimeoutError:
                continue


async def main() -> None:
    settings = Settings.from_env()
    database = Database(settings.database_path)
    await asyncio.to_thread(database.initialize)
    worker = Worker(JobService(database, settings), GigaChatProvider(settings))
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(signum, stop.set)
    await asyncio.gather(*(worker.serve(stop) for _ in range(settings.hako_concurrency)))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
