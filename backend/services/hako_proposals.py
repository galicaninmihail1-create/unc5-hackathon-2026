"""Review case-analysis proposals without granting the model write permissions."""

from __future__ import annotations

import json
from itertools import islice
from sqlite3 import Connection, Row

from backend.ai.case_analysis import evidence_key
from backend.api.case_models import RequirementInput
from backend.api.plan_models import DraftWrite
from backend.database.store import encode
from backend.services.cases import CaseService, _latest, _version
from backend.services.errors import DomainError, not_found
from backend.services.external_processing import current_receipt
from backend.services.governance_policy import require_preparation
from backend.services.hako_jobs import JobService, fresh, iso, visible_job
from backend.services.hako_public import public_basis, public_notices
from backend.services.launch import apply_launch
from backend.services.planning import write_draft


class ProposalService:
    def __init__(self, jobs: JobService) -> None:
        self.jobs = jobs

    def _view(self, conn: Connection, proposal: Row) -> dict:
        job = self.jobs._get(conn, proposal["job_id"])
        return {
            "id": proposal["id"],
            "project_id": proposal["project_id"],
            "job_id": proposal["job_id"],
            "type": job["operation"],
            "validation_status": proposal["validation_status"],
            "review_status": proposal["review_status"],
            "stale": proposal["review_status"] == "pending"
            and not fresh(conn, job, self.jobs.settings),
            "result": json.loads(proposal["result"]) if proposal["result"] else None,
            "notices": public_notices(json.loads(proposal["notices"])),
            "provenance": {"source": "hako"}
            | public_basis(job["case_version_id"], json.loads(job["input"])),
            "created_at": iso(proposal["created_at"]),
            "reviewer_id": proposal["reviewer_id"],
            "reviewed_at": iso(proposal["reviewed_at"]),
            "review_reason": (
                json.loads(proposal["review_input"]).get("reason")
                if proposal["review_input"]
                else None
            ),
            "applied_revision_id": proposal["applied_revision_id"],
            "applied_launch_id": proposal["applied_launch_id"],
            "applied_plan_id": proposal["applied_plan_id"],
        }

    @staticmethod
    def _row(conn: Connection, project: str, proposal: str) -> Row:
        row = conn.execute(
            "SELECT * FROM ai_proposals WHERE project_id=? AND id=?",
            (project, proposal),
        ).fetchone()
        if row is None or not current_receipt(conn, row["job_id"]):
            raise not_found("Предложение")
        return row

    def list(self, project: str, limit: int, offset: int) -> list[dict]:
        with self.jobs.database.transaction() as repo:
            conn = repo.connection
            conn.row_factory = Row
            collection = conn.execute(
                "SELECT * FROM ai_proposals WHERE project_id=? ORDER BY rowid DESC", (project,)
            )
            page = islice(
                (
                    row
                    for row in collection
                    if current_receipt(conn, row["job_id"])
                    and visible_job(conn, self.jobs._get(conn, row["job_id"]))
                ),
                offset,
                offset + limit,
            )
            return [self._view(conn, row) for row in page]

    def get(self, project: str, proposal: str) -> dict:
        with self.jobs.database.transaction() as repo:
            conn = repo.connection
            conn.row_factory = Row
            row = self._row(conn, project, proposal)
            if not visible_job(conn, self.jobs._get(conn, row["job_id"])):
                raise not_found("Предложение")
            return self._view(conn, row)

    def review(
        self,
        project: str,
        proposal: str,
        actor: str,
        key: str,
        action: str,
        body: dict,
    ) -> dict:
        with self.jobs.database.transaction(write=True) as repo:
            conn = repo.connection
            conn.row_factory = Row
            require_preparation(conn, project, actor)
            row = self._row(conn, project, proposal)
            if self.jobs._get(conn, row["job_id"])["operation"] == "result_review":
                raise DomainError(
                    "use_result_review", "Рассмотрите замечания в команде завершения задачи."
                )
            payload = encode({"action": action} | body)
            replay = conn.execute(
                "SELECT * FROM ai_proposals WHERE project_id=? AND review_key=?",
                (project, key),
            ).fetchone()
            if replay:
                if (
                    replay["id"] != proposal
                    or replay["review_input"] != payload
                    or replay["reviewer_id"] != actor
                ):
                    raise DomainError(
                        "idempotency_conflict", "Ключ уже использован для другого запроса."
                    )
                return self._view(conn, replay)
            if row["review_status"] != "pending":
                raise DomainError("proposal_reviewed", "Предложение уже рассмотрено.")
            applied, launch_id, plan_id = None, None, None
            if action == "accepted":
                job = self.jobs._get(conn, row["job_id"])
                if job["operation"] == "case_analysis":
                    applied = self._apply(conn, project, actor, row, body["expected_version"])
                else:
                    if row["validation_status"] != "valid":
                        raise DomainError("proposal_invalid", "Предложение не прошло проверку.")
                    if not fresh(conn, job, self.jobs.settings):
                        raise DomainError(
                            "proposal_stale", "Исходные данные или полномочия изменились."
                        )
                    result = json.loads(row["result"])
                    if job["operation"] == "plan_generation":
                        draft = write_draft(
                            conn,
                            project,
                            actor,
                            DraftWrite.model_validate(
                                {
                                    "expected_version": body["expected_version"],
                                    "passport_id": json.loads(job["input"])["passport_id"],
                                    "reason": f"Перенос предложения Hako {proposal}.",
                                    "plan": result["plan"],
                                }
                            ),
                            as_of=self.jobs.planning_clock(),
                            source="hako",
                            replace_draft=body.get("replace_draft", False),
                        )
                        plan_id = draft["id"]
                    else:
                        launch_id = apply_launch(
                            conn,
                            project,
                            actor,
                            job["operation"],
                            result,
                            body["expected_version"],
                            body.get("replace_draft", False),
                        )
            conn.execute(
                """UPDATE ai_proposals SET review_status=?, review_key=?, review_input=?,
                   reviewer_id=?, reviewed_at=?, applied_revision_id=?,
                   applied_launch_id=?, applied_plan_id=?
                   WHERE id=?""",
                (
                    action,
                    key,
                    payload,
                    actor,
                    self.jobs.clock(),
                    applied,
                    launch_id,
                    plan_id,
                    proposal,
                ),
            )
            return self._view(conn, self._row(conn, project, proposal))

    def _apply(
        self,
        conn: Connection,
        project: str,
        actor: str,
        row: Row,
        expected: int,
    ) -> str:
        if row["validation_status"] != "valid":
            raise DomainError("proposal_invalid", "Предложение не прошло проверку.")
        job = self.jobs._get(conn, row["job_id"])
        if not fresh(conn, job, self.jobs.settings):
            raise DomainError("proposal_stale", "Исходные данные или полномочия изменились.")
        case_id = job["case_version_id"]
        case = CaseService._source_case(conn, project, case_id)
        current = _latest(conn, project, "draft")
        published = _latest(conn, project, "approved")
        latest = current["draft_version"] if current else 0
        _version(expected, latest)
        if (
            current
            and current["case_version_id"] != case_id
            and (not published or latest > published["draft_version"])
        ):
            raise DomainError(
                "draft_requires_rebase", "Сначала перенесите ручной черновик на текущий кейс."
            )
        retained = current["items"] if current and current["case_version_id"] == case_id else []
        keys = {evidence_key(item) for item in retained}
        incoming = [
            RequirementInput.model_validate(item)
            for item in json.loads(row["result"])["items"]
            if evidence_key(item) not in keys
        ]
        if not incoming:
            raise DomainError("proposal_empty", "В предложении нет новых пунктов для черновика.")
        if len(retained) + len(incoming) > 100:
            raise DomainError("draft_limit", "Превышен лимит пунктов черновика.", 422)
        merged = retained + CaseService._draft_items(conn, project, actor, case, incoming)
        return CaseService._insert_revision(
            conn,
            project,
            actor,
            case_id,
            latest + 1,
            "draft",
            f"Перенос предложения Hako {row['id']}. Пункты требуют проверки.",
            merged,
        )["id"]
