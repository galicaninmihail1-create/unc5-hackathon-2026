"""Read historical coach replies and preserve legacy draft validation."""

from pydantic import ValidationError

from backend.api.models import (
    ARTIFACT_MODELS,
    ArtifactKind,
    CoachAdvice,
    CoachReply,
    CoachRequest,
    Hypothesis,
)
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
    def __init__(self, projects: ProjectService) -> None:
        self.projects = projects

    def record_advice(
        self, project_id: str, request: CoachRequest, advice: CoachAdvice, context: dict
    ) -> dict:
        """Validate a previously supplied advice against its captured legacy snapshot."""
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
        with self.projects.database.transaction(write=True) as repo:
            require(repo, "projects", project_id)
            return repo.save("coach_replies", record)

    def history(self, project_id: str) -> list[dict]:
        with self.projects.database.transaction() as repo:
            require(repo, "projects", project_id)
            rows = repo.list("coach_replies", project_id)
        for row in rows:
            advice = row["advice"]
            # Legacy drafts are stored as plain JSON. Reuse the artifact's schema on read.
            draft = advice.get("draft")
            if draft is not None:
                advice["draft"] = None
                if isinstance(draft, dict) and (model := ARTIFACT_MODELS.get(row["mode"])):
                    allowed = {key: draft[key] for key in model.model_fields if key in draft}
                    try:
                        advice["draft"] = model.model_validate(allowed).model_dump(
                            mode="json", exclude_unset=True
                        )
                    except ValidationError:
                        pass
            row["advice"] = {key: advice[key] for key in CoachAdvice.model_fields if key in advice}
        return [{key: row[key] for key in CoachReply.model_fields if key in row} for row in rows]
