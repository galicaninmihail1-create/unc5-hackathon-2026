"""Build context and store AI advice separately from user-approved project data."""

from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from backend.ai.provider import CoachProvider
from backend.api.models import ARTIFACT_MODELS, ArtifactKind, CoachAdvice, CoachRequest, Hypothesis
from backend.services.errors import DomainError
from backend.services.projects import ProjectService, new_record, require


def _draft_hypotheses(proposed: list[dict], saved: list[dict]) -> list[dict]:
    if not isinstance(proposed, list):
        raise ValueError("Expected a list of hypotheses")
    # Trials with the same statement can use different verification criteria.
    # Preserve the team's evidence only for the precise claim it tested.
    recorded: dict[tuple[str, str], list[dict]] = {}
    for item in saved:
        if item["evidence"]:
            key = (item["statement"], item["validation_criteria"])
            recorded.setdefault(key, []).append(item)

    result = []
    for item in proposed:
        candidate = Hypothesis.model_validate(item | {"status": "unverified", "evidence": ""})
        matches = recorded.get((candidate.statement, candidate.validation_criteria))
        result.append(matches.pop(0) if matches else candidate.model_dump())
    for remaining in recorded.values():
        result.extend(remaining)
    return result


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
                saved = context["artifacts"].get(kind, {})
                # Do not let AI fabricate observations or validated research evidence.
                if kind == ArtifactKind.USER_RESEARCH:
                    proposed["observations"] = saved.get("observations", [])
                if kind == ArtifactKind.RESEARCH_PLAN and "hypotheses" in proposed:
                    proposed["hypotheses"] = _draft_hypotheses(
                        proposed["hypotheses"], saved.get("hypotheses", [])
                    )
                draft = (
                    ARTIFACT_MODELS[kind].model_validate(saved | proposed).model_dump(mode="json")
                )
                advice = advice.model_copy(update={"draft": draft})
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
