"""Case versions, requirement history and transactional approval."""

import hashlib
import json
from contextlib import nullcontext
from dataclasses import asdict
from sqlite3 import Connection, Row
from time import time
from typing import TYPE_CHECKING
from unicodedata import category
from uuid import uuid4

from backend.api.case_models import ApproveRequirements, DraftWrite, ManualCase, RequirementInput
from backend.database.hako import stale_jobs
from backend.database.store import Database, Repository, encode
from backend.services import case_documents, governance_policy
from backend.services.auth import ProjectRole, unauthenticated, user_for_session
from backend.services.case_sources import validated_evidence
from backend.services.errors import DomainError, not_found
from backend.services.projects import now

if TYPE_CHECKING:
    from backend.services.hako_jobs import JobService

CASE_COLUMNS = "id, project_id, version, author_id, created_at, source_type, filename, sha256"
REVISION_COLUMNS = (
    "id, project_id, case_version_id, draft_version, kind, author_id, created_at, reason"
)


def _version(expected: int, current: int) -> None:
    if expected != current:
        raise DomainError("version_conflict", "Данные изменились. Загрузите текущую версию.")


def _case_version(conn: Connection, project: str) -> int:
    return conn.execute(
        "SELECT coalesce(max(version), 0) FROM case_versions WHERE project_id = ?",
        (project,),
    ).fetchone()[0]


def _case(row: Row, *, details: bool) -> dict:
    result = dict(row)
    if details:
        extraction = json.loads(result.pop("extraction"))
        result.update(
            text=extraction["text"],
            segments=extraction["segments"],
            extraction_status=extraction["status"],
            extraction_error=extraction["error"],
            unreadable_pages=extraction["unreadable_pages"],
        )
    else:
        result["unreadable_pages"] = json.loads(result["unreadable_pages"])
    return result


def _current_case(conn: Connection, project: str, version_id: str | None = None) -> Row | None:
    if version_id is not None:
        return conn.execute(
            f"SELECT {CASE_COLUMNS}, extraction FROM case_versions WHERE project_id=? AND id=?",
            (project, version_id),
        ).fetchone()
    return conn.execute(
        f"""SELECT {CASE_COLUMNS}, extraction FROM case_versions WHERE project_id=?
            ORDER BY version DESC LIMIT 1""",
        (project,),
    ).fetchone()


def _revision(row: Row | None) -> dict | None:
    if row is None:
        return None
    data = dict(row)
    if "items" in data:
        data["items"] = json.loads(data["items"])
    return data


def _latest(conn: Connection, project: str, kind: str) -> dict | None:
    return _revision(
        conn.execute(
            f"""SELECT {REVISION_COLUMNS}, items FROM requirement_revisions
            WHERE project_id=? AND kind=? ORDER BY draft_version DESC LIMIT 1""",
            (project, kind),
        ).fetchone()
    )


def _latest_case_and_requirements(conn: Connection, project: str) -> tuple:
    case = conn.execute(
        """SELECT id, version, json_extract(extraction, '$.status') FROM case_versions
           WHERE project_id=? ORDER BY version DESC LIMIT 1""",
        (project,),
    ).fetchone()
    revisions = {
        kind: conn.execute(
            """SELECT case_version_id, draft_version FROM requirement_revisions
               WHERE project_id=? AND kind=? ORDER BY draft_version DESC LIMIT 1""",
            (project, kind),
        ).fetchone()
        for kind in ("draft", "approved")
    }
    return case, revisions["draft"], revisions["approved"]


def case_lobby_state(conn: Connection, project: str) -> dict:
    case, draft, approved = _latest_case_and_requirements(conn, project)
    source = case[0] if case else None
    needs_review = bool(approved and approved[0] != source)
    current_draft = bool(draft and draft[0] == source)
    return {
        "case_status": case[2] if case else "missing",
        "case_version": case[1] if case else None,
        "case_version_id": source,
        "effective_case_version_id": approved[0] if approved else None,
        "has_requirements_draft": bool(draft and (not approved or draft[1] > approved[1])),
        "draft_needs_review": bool(
            draft and not current_draft and (not approved or draft[1] > approved[1])
        ),
        "has_approved_requirements": bool(approved),
        "requirements_needs_review": needs_review,
        "requirements_status": (
            "needs_review"
            if needs_review
            else "approved"
            if approved
            else "draft"
            if draft
            else "missing"
        ),
    }


def _diff(approved: dict | None, draft: dict | None) -> dict | None:
    if draft is None:
        return None
    before = {item["id"]: item for item in (approved or {"items": []})["items"]}
    after = {item["id"]: item for item in draft["items"]}
    return {
        "added": sorted(after.keys() - before.keys()),
        "removed": sorted(before.keys() - after.keys()),
        "changed": sorted(id_ for id_ in before.keys() & after.keys() if before[id_] != after[id_]),
    }


def _preserve_mandatory(previous: list[dict], current: list[dict]) -> None:
    by_id = {item["id"]: item for item in current}
    for item in previous:
        if not (
            item["mandatory"]
            and item["origin"] == "organizer"
            and item["review_status"] == "confirmed"
        ):
            continue
        revised = by_id.get(item["id"])
        retained = (
            revised
            and revised["mandatory"]
            and revised["origin"] == "organizer"
            and revised["review_status"] != "rejected"
        )
        explicitly_rejected = (
            revised
            and revised["review_status"] == "rejected"
            and revised["description"] == item["description"]
            and revised["origin"] == "organizer"
        )
        if not (retained or explicitly_rejected):
            raise DomainError(
                "mandatory_requirement_removed",
                "Сохраните обязательное требование либо явно отклоните его с причиной.",
                422,
            )


class CaseService:
    def __init__(self, database: Database, jobs: "JobService") -> None:
        self.database, self.jobs = database, jobs

    def require_case_access(self, project: str, actor: str) -> None:
        with self.database.transaction() as repo:
            governance_policy.require_input_admin(repo.connection, project, actor)

    def get_case(self, project: str, version_id: str | None = None) -> dict:
        with self.database.transaction() as repo:
            governance_policy.require_team_view(repo.connection, project)
            conn = repo.connection
            conn.row_factory = Row
            row = _current_case(conn, project, version_id)
            if row is None:
                raise not_found("Версия кейса")
            return _case(row, details=True)

    def case_history(self, project: str, limit: int, offset: int) -> list[dict]:
        with self.database.transaction() as repo:
            governance_policy.require_team_view(repo.connection, project)
            conn = repo.connection
            conn.row_factory = Row
            rows = conn.execute(
                f"""SELECT {CASE_COLUMNS},
                       json_extract(extraction, '$.status') AS extraction_status,
                       json_extract(extraction, '$.error') AS extraction_error,
                       json_extract(extraction, '$.unreadable_pages') AS unreadable_pages
                    FROM case_versions WHERE project_id=? ORDER BY version DESC LIMIT ? OFFSET ?""",
                (project, limit, offset),
            )
            return [_case(row, details=False) for row in rows]

    def _save_case(
        self,
        project: str,
        actor: str,
        expected: int,
        source_type: str,
        filename: str | None,
        original: bytes,
        result: case_documents.Extraction,
        token: str | None = None,
    ) -> dict:
        with self.database.transaction(write=True) as repo:
            conn = repo.connection
            governance_policy.require_input_admin(conn, project, actor)
            if source_type != "manual" and user_for_session(conn, token).id != actor:
                raise unauthenticated()
            _version(expected, _case_version(conn, project))
            id_, ts, checksum = str(uuid4()), now(), hashlib.sha256(original).hexdigest()
            conn.execute(
                """INSERT INTO case_versions (id, project_id, version, author_id, created_at,
                          source_type, filename, sha256, original, extraction)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    id_,
                    project,
                    expected + 1,
                    actor,
                    ts,
                    source_type,
                    filename,
                    checksum,
                    original,
                    encode(asdict(result)),
                ),
            )
            stale_jobs(conn, project, self.jobs.clock(), case_only=True)
            if result.status == "ready":
                self.jobs.enqueue(conn, project, actor, id_)
            conn.row_factory = Row
            return _case(_current_case(conn, project, id_), details=True)

    def manual(self, project: str, actor: str, body: ManualCase) -> dict:
        if not body.text.strip() or not case_documents.valid_text(body.text):
            raise DomainError("invalid_case_text", "Введите читаемый текст кейса.", 422)
        result = case_documents.combine(iter([body.text]), "text")
        return self._save_case(
            project, actor, body.expected_version, "manual", None, body.text.encode(), result
        )

    def upload(
        self,
        project: str,
        actor: str,
        expected: int,
        filename: str,
        raw: bytes,
        token: str | None,
    ) -> dict:
        if (
            not filename
            or len(filename) > 160
            or filename != filename.strip()
            or any(c in filename for c in "/\\:")
            or any(category(c)[0] == "C" for c in filename)
            or filename.startswith(".")
        ):
            raise DomainError("invalid_filename", "Недопустимое имя файла.", 422)
        source_type = filename.rpartition(".")[2].lower()
        if source_type not in {"pdf", "docx", "txt"}:
            raise DomainError("unsupported_case_format", "Загрузите PDF, DOCX или TXT.", 415)
        if len(raw) > case_documents.MAX_FILE:
            raise DomainError("file_too_large", "Файл превышает лимит размера.", 413)
        with self.database.transaction() as repo:
            _version(expected, _case_version(repo.connection, project))
        result = case_documents.extract(source_type, raw)
        if result.error == "format_mismatch":
            raise DomainError("unsupported_case_format", "Содержимое не совпадает с форматом.", 415)
        return self._save_case(project, actor, expected, source_type, filename, raw, result, token)

    def state(self, project: str, role: ProjectRole) -> dict:
        with self.database.transaction() as repo:
            conn = repo.connection
            mentor = governance_policy.mentor_scope(conn, project)
            can_decide = mentor and "requirements" in mentor.actions
            if mentor and not (mentor.team or can_decide):
                raise not_found("Рабочая область")
            conn.row_factory = Row
            case, latest_draft, latest_approval = _latest_case_and_requirements(conn, project)
            approved = _latest(conn, project, "approved")
            draft = (
                _latest(conn, project, "draft")
                if (role != ProjectRole.MENTOR or can_decide)
                and latest_draft
                and (not latest_approval or latest_draft[1] > latest_approval[1])
                else None
            )
            case_id = case[0] if case else None
            previous = None
            if draft is None and approved:
                previous = _revision(
                    conn.execute(
                        f"""SELECT {REVISION_COLUMNS}, items FROM requirement_revisions
                        WHERE project_id=? AND kind='approved' AND draft_version<?
                        ORDER BY draft_version DESC LIMIT 1""",
                        (project, approved["draft_version"]),
                    ).fetchone()
                )
            return {
                "current_case_version_id": case_id,
                "draft_version": latest_draft[1] if latest_draft else 0,
                "draft_needs_review": bool(draft and draft["case_version_id"] != case_id),
                "needs_review": bool(approved and approved["case_version_id"] != case_id),
                "draft": draft,
                "approved": approved,
                "diff": _diff(approved, draft) if draft is not None else _diff(previous, approved),
            }

    def history(self, project: str, role: ProjectRole, limit: int, offset: int) -> list[dict]:
        with self.database.transaction() as repo:
            governance_policy.require_team_view(repo.connection, project)
            conn = repo.connection
            conn.row_factory = Row
            rows = conn.execute(
                f"""SELECT {REVISION_COLUMNS} FROM requirement_revisions
                    WHERE project_id=? AND (kind='approved' OR ?='teamlead')
                    ORDER BY draft_version DESC, kind LIMIT ? OFFSET ?""",
                (project, role, limit, offset),
            )
            return [dict(row) for row in rows]

    def get_revision(self, project: str, role: ProjectRole, version_id: str) -> dict:
        with self.database.transaction() as repo:
            governance_policy.require_team_view(repo.connection, project)
            conn = repo.connection
            conn.row_factory = Row
            row = conn.execute(
                f"""SELECT {REVISION_COLUMNS}, items FROM requirement_revisions
                    WHERE project_id=? AND id=? AND (kind='approved' OR ?='teamlead')""",
                (project, version_id, role),
            ).fetchone()
            if row is None:
                raise not_found("Версия требований")
            return _revision(row)

    @staticmethod
    def _source_case(conn: Connection, project: str, case_id: str) -> dict:
        current = _current_case(conn, project)
        if current is None or current["id"] != case_id:
            raise DomainError("stale_case_version", "Выберите текущую редакцию кейса.")
        return _case(current, details=True)

    @staticmethod
    def _insert_revision(
        conn: Connection,
        project: str,
        actor: str,
        case_id: str,
        version: int,
        kind: str,
        reason: str,
        items: list[dict],
        key: str | None = None,
    ) -> dict:
        id_, ts = str(uuid4()), now()
        conn.execute(
            """INSERT INTO requirement_revisions (id, project_id, case_version_id, draft_version,
                   kind, author_id, created_at, reason, items, idempotency_key)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (id_, project, case_id, version, kind, actor, ts, reason, encode(items), key),
        )
        stale_jobs(conn, project, time(), case_only=kind == "draft")
        return dict(
            id=id_,
            project_id=project,
            case_version_id=case_id,
            draft_version=version,
            kind=kind,
            reason=reason,
            items=items,
            created_at=ts,
            author_id=actor,
        )

    def save_draft(self, project: str, actor: str, body: DraftWrite) -> dict:
        with self.database.transaction(write=True) as repo:
            conn = repo.connection
            conn.row_factory = Row
            governance_policy.require_preparation(conn, project, actor)
            case = self._source_case(conn, project, str(body.case_version_id))
            latest = _latest(conn, project, "draft")
            version = latest["draft_version"] if latest else 0
            _version(body.expected_version, version)
            reason = body.reason.strip()
            if latest and not reason:
                raise DomainError("revision_reason_required", "Укажите причину изменения.", 422)
            items = self._draft_items(conn, project, actor, case, body.items)
            return self._insert_revision(
                conn, project, actor, case["id"], version + 1, "draft", reason, items
            )

    @staticmethod
    def _draft_items(
        conn: Connection,
        project: str,
        actor: str,
        case: dict,
        inputs: list[RequirementInput],
    ) -> list[dict]:
        items = []
        seen = set()
        for item in inputs:
            id_ = str(item.id) if item.id else str(uuid4())
            if id_ in seen:
                raise DomainError("duplicate_requirement", "Требование указано дважды.", 422)
            seen.add(id_)
            evidence = validated_evidence(item, case, project)
            if item.id is None:
                author = actor
                conn.execute("INSERT INTO requirement_ids VALUES (?, ?, ?)", (id_, project, actor))
            else:
                existing = conn.execute(
                    "SELECT author_id FROM requirement_ids WHERE project_id=? AND id=?",
                    (project, id_),
                ).fetchone()
                if existing is None:
                    raise not_found("Требование")
                author = existing[0]
            items.append(
                item.model_dump(mode="json")
                | {
                    "id": id_,
                    "author_id": author,
                    "source": evidence,
                    "description": item.description.strip(),
                }
            )
        return items

    def approve(
        self,
        project: str,
        actor: str,
        key: str,
        body: ApproveRequirements,
        *,
        governance_repo: Repository | None = None,
    ) -> dict:
        transaction = (
            nullcontext(governance_repo)
            if governance_repo
            else self.database.transaction(write=True)
        )
        with transaction as repo:
            conn = repo.connection
            if governance_repo is None:
                governance_policy.require_direct(conn, project, actor)
            conn.row_factory = Row
            case_id, reason = str(body.case_version_id), body.reason
            replay = conn.execute(
                f"""SELECT {REVISION_COLUMNS}, items FROM requirement_revisions
                    WHERE project_id=? AND idempotency_key=?""",
                (project, key),
            ).fetchone()
            if replay is not None:
                if (replay["case_version_id"], replay["draft_version"], replay["reason"]) != (
                    case_id,
                    body.expected_version,
                    reason,
                ):
                    raise DomainError(
                        "idempotency_conflict", "Ключ уже использован для другого запроса."
                    )
                return _revision(replay)
            case = self._source_case(conn, project, case_id)
            if case["extraction_status"] != "ready":
                raise DomainError("case_text_unavailable", "Добавьте читаемый текст кейса.")
            draft = _latest(conn, project, "draft")
            _version(body.expected_version, draft["draft_version"] if draft else 0)
            if draft["case_version_id"] != case_id:
                raise DomainError("stale_case_version", "Черновик относится к предыдущей редакции.")
            approved = _latest(conn, project, "approved")
            if approved and approved["draft_version"] == body.expected_version:
                raise DomainError("draft_already_approved", "Эта версия уже утверждена.")
            if case["unreadable_pages"] and not reason.strip():
                raise DomainError(
                    "unreadable_pages_reason_required",
                    "Укажите, как учтены страницы без доступного текста.",
                    422,
                )
            items = draft["items"]
            if approved and approved["case_version_id"] == case_id:
                _preserve_mandatory(approved["items"], items)
            for data in items:
                item = RequirementInput.model_validate(
                    {k: v for k, v in data.items() if k != "author_id"}
                )
                validated_evidence(item, case, project)
                if item.mandatory and item.review_status == "pending":
                    raise DomainError(
                        "mandatory_unreviewed", "Проверьте обязательные требования.", 422
                    )
            if not any(item["review_status"] == "confirmed" for item in items):
                raise DomainError(
                    "requirements_incomplete", "Подтвердите хотя бы одно требование.", 422
                )
            return self._insert_revision(
                conn, project, actor, case_id, body.expected_version, "approved", reason, items, key
            )
