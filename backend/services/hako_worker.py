"""Run a persistent Hako queue consumer with python -m backend.services.hako_worker."""

import asyncio
import logging
import signal
import sqlite3
from collections.abc import Awaitable, Callable
from functools import partial
from sqlite3 import Connection

from backend.ai.case_analysis import (
    MAX_CONTEXT,
    AnalysisProvider,
    AnalysisReply,
    InvalidAnalysis,
    validate_analysis,
)
from backend.ai.hako_assistance import enforce_advisory_output
from backend.ai.hako_core import ComposedPrompt, compose_prompt
from backend.ai.hako_dialogue import validate_dialogue
from backend.ai.launch_analysis import validate_launch
from backend.ai.provider import GigaChatProvider
from backend.config import Settings
from backend.database.store import Database
from backend.services import external_processing
from backend.services.errors import DomainError
from backend.services.external_processing import TransferEvidence
from backend.services.hako_jobs import SAFE_ERRORS, JobService, PreparedContext

logger = logging.getLogger(__name__)


class Worker:
    def __init__(
        self,
        jobs: JobService,
        provider: AnalysisProvider,
        *,
        offline_reply: Callable[[ComposedPrompt], Awaitable[AnalysisReply]] | None = None,
        external_admission: Callable[[Connection, PreparedContext], bool | TransferEvidence | None]
        | None = None,
    ) -> None:
        self.jobs, self.provider = jobs, provider
        self.offline_reply = offline_reply
        self.external_admission = external_admission
        self._local_provider = False

    @classmethod
    def for_local_provider(
        cls,
        jobs: JobService,
        provider: AnalysisProvider,
        *,
        offline_reply: Callable[[ComposedPrompt], Awaitable[AnalysisReply]] | None = None,
    ) -> "Worker":
        """Register a trusted in-process fixture explicitly, outside transport wiring."""
        if isinstance(provider, GigaChatProvider):
            raise ValueError("The GigaChat adapter requires external admission")
        worker = cls(jobs, provider, offline_reply=offline_reply)
        worker._local_provider = True
        return worker

    async def once(self) -> bool:
        claimed = await asyncio.to_thread(self.jobs.claim, dialogue=self.offline_reply is not None)
        if claimed is None:
            return False
        await self.run(*claimed)
        return True

    def _prepare_reply(
        self, prepared: PreparedContext, repair_code: str | None
    ) -> Callable[[], Awaitable[AnalysisReply]]:
        if prepared.operation == "conversation":
            if self.offline_reply is None or not self.jobs.offline_dialogue:
                raise DomainError(
                    "ai_unavailable", "Интеллектуальная помощь сейчас недоступна.", 503
                )
            prompt = compose_prompt("conversation", context=prepared.text, repair_code=repair_code)
            if len(prompt.system) + len(prompt.user) > MAX_CONTEXT:
                raise DomainError("ai_context_too_large", "Данные превышают бюджет анализа.", 413)
            return partial(self.offline_reply, prompt)
        provider = self.provider
        if type(provider) is GigaChatProvider:
            prompt = provider.prepare_prompt(prepared.operation, prepared.text, repair_code)
            return partial(provider.send_prompt, prompt)

        async def send() -> AnalysisReply:
            if prepared.operation == "case_analysis":
                return await provider.analyze_case(prepared.text, repair_code)
            return await provider.analyze_launch(prepared.operation, prepared.text, repair_code)

        return send

    async def _send_with_revocation(
        self, send: Callable[[], Awaitable[AnalysisReply]], prepared: PreparedContext
    ) -> AnalysisReply:
        # A check cannot recall bytes already delivered. Cancel cooperatively
        # while in flight and still recheck in the final write transaction.
        pending = asyncio.ensure_future(send())
        try:
            while not pending.done():
                done, _ = await asyncio.wait((pending,), timeout=0.25)
                if not done and not await asyncio.to_thread(self.jobs.handoff_current, prepared):
                    raise DomainError("context_changed", "Основание обработки изменилось.")
            return pending.result()
        finally:
            if not pending.done():
                pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)

    async def run(self, job: str, token: str) -> None:
        try:
            prepared = await asyncio.to_thread(
                self.jobs.context,
                job,
                token,
                external=self.external_admission is not None and not self._local_provider,
            )
        except DomainError as exc:
            await asyncio.to_thread(self.jobs.complete, job, token, error=exc.code)
            return
        if prepared is None:
            return
        case = prepared.validation
        local = self._local_provider
        evidence: TransferEvidence | None = None

        def admit(conn: Connection, scope: PreparedContext) -> bool:
            nonlocal evidence
            if self.external_admission is None:
                return False
            if isinstance(self.provider, GigaChatProvider):
                # The adapter's fallback constructs the live client even for a
                # false-valued injected object. Only offline doubles are allowed.
                if (
                    not self.provider.client
                    or self.provider.settings.hako_model != self.jobs.settings.hako_model
                ):
                    return False
                from backend.ai.client import GigaChatClient

                if isinstance(self.provider.client, GigaChatClient):
                    return False
            grant = self.external_admission(conn, scope)
            if isinstance(grant, TransferEvidence):
                if external_processing.seal(grant) != scope.pinned_grant:
                    return False
                if evidence is not None and grant != evidence:
                    return False
                evidence = grant
                return True
            return evidence is None and grant is True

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
            allowed = await asyncio.to_thread(
                self.jobs.authorize_dispatch,
                job,
                token,
                reserved,
                prepared,
                repair=repair,
                local=local,
                external_admission=None if local else admit,
            )
            if not allowed:
                return
            if not local and not await asyncio.to_thread(
                self.jobs.begin_handoff, reserved, prepared
            ):
                return
            try:
                async with asyncio.timeout(self.jobs.timeout):
                    reply = (
                        await send() if local else await self._send_with_revocation(send, prepared)
                    )
            except asyncio.CancelledError:
                if not local:
                    await asyncio.to_thread(self.jobs.usage, reserved, None, "unknown")
                raise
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
            if not isinstance(reply, AnalysisReply):
                await self._failure(job, token, reserved, "ai_unavailable", repair, prepared)
                return
            try:
                if prepared.operation == "conversation":
                    result, notes = validate_dialogue(reply, prepared.validation)
                elif prepared.operation == "case_analysis":
                    result, notes = validate_analysis(reply, case, prepared.project_id)
                else:
                    result, notes = validate_launch(reply, case)
                if prepared.operation != "conversation":
                    enforce_advisory_output(result)
                if not local:
                    try:
                        external_processing.check_projection(result)
                    except DomainError:
                        raise InvalidAnalysis("response_material_restricted") from None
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
                        external_admission=admit if evidence is not None else None,
                    )
            else:
                await asyncio.to_thread(self.jobs.usage, reserved, reply, "received")
                await asyncio.to_thread(
                    self.jobs.complete,
                    job,
                    token,
                    result=result,
                    notes=notes,
                    prepared=prepared,
                    external_admission=admit if evidence is not None else None,
                )
                return

    async def _failure(
        self, job: str, token: str, call: str, error: str, repair: bool, prepared: PreparedContext
    ) -> None:
        uncertain = not self._local_provider and error in {"ai_timeout", "ai_unavailable"}
        await asyncio.to_thread(self.jobs.usage, call, None, "unknown" if uncertain else error)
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
    _install_signal_handlers(loop, stop)
    await asyncio.gather(*(worker.serve(stop) for _ in range(settings.hako_concurrency)))


def _install_signal_handlers(loop: asyncio.AbstractEventLoop, stop: asyncio.Event) -> None:
    """Register shutdown signals cross-platform (POSIX event loop or Windows fallback)."""
    for signum in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(signum, stop.set)
        except NotImplementedError:
            try:
                signal.signal(signum, lambda *_args: loop.call_soon_threadsafe(stop.set))
            except (ValueError, OSError):
                logger.warning("Unable to install signal handler for %s", signum)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
