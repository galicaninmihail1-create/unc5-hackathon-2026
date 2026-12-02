"""Build context and store AI advice separately from user-approved project data."""

from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from backend.ai.provider import CoachProvider
from backend.api.models import ARTIFACT_MODELS, ArtifactKind, CoachAdvice, CoachRequest
from backend.services.errors import DomainError
from backend.services.projects import ProjectService, new_record, require


class CoachService:
    def __init__(self, projects: ProjectService, provider: CoachProvider) -> None:
        self.projects = projects
        self.provider = provider

    async def advise(self, project_id: str, request: CoachRequest) -> dict:
        context = await run_in_threadpool(self.projects.context, project_id)
        advice = await self.provider.advise(request.mode, request.message, context)
        try:
            advice = CoachAdvice.model_validate(advice)
            if advice.draft is not None:
                kind = ArtifactKind(request.mode.value)
                proposed = advice.draft.copy()
                # Do not let AI fabricate observations or validated research evidence.
                if kind == ArtifactKind.USER_RESEARCH:
                    observations = (
                        context["artifacts"].get("user_research", {}).get("observations", [])
                    )
                    proposed["observations"] = observations
                if kind == ArtifactKind.RESEARCH_PLAN:
                    for hypothesis in proposed.get("hypotheses", []):
                        hypothesis.update(status="unverified", evidence="")
                advice.draft = (
                    ARTIFACT_MODELS[kind]
                    .model_validate(context["artifacts"].get(kind, {}) | proposed)
                    .model_dump(mode="json")
                )
        except (ValueError, TypeError, AttributeError, ValidationError) as exc:
            raise DomainError(
                "ai_invalid_response", "Черновик ИИ не прошёл проверку формата.", 502
            ) from exc
        record = new_record(
            {
                **request.model_dump(mode="json"),
                "advice": advice.model_dump(mode="json"),
                "base_version": context["artifact_versions"].get(request.mode, 0)
                if advice.draft is not None
                else None,
            },
            project_id,
        )
        record.pop("updated_at")
        # No transaction or DB lock is held while awaiting the remote provider.
        return await run_in_threadpool(self._save_reply, project_id, record)

    def _save_reply(self, project_id: str, record: dict) -> dict:
        with self.projects.database.transaction(write=True) as repo:
            require(repo, "projects", project_id)
            return repo.save("coach_replies", record)

    def history(self, project_id: str) -> list[dict]:
        with self.projects.database.transaction() as repo:
            require(repo, "projects", project_id)
            return repo.list("coach_replies", project_id)
