"""Find a direct, attributable answer without interpreting uncertain project text."""

import json
import re
from sqlite3 import Connection

from backend.ai.hako_context import check_material
from backend.services.errors import DomainError

# Only quote a complete labelled fact. Do not infer e.g. projector availability
# from an instruction for projects that happen to use one.
_FIELDS = {
    "defense_duration": ("продолжительность защиты", "длительность защиты", "defense duration"),
    "submission_format": ("формат сдачи", "формат подачи", "submission format"),
    "tools": ("допустимые инструменты", "разрешённые инструменты", "allowed tools"),
    "projector": ("проектор", "наличие проектора", "projector"),
    "screen": ("экран", "наличие экрана", "screen"),
    "rules": ("регламент", "rules"),
    "case": ("условия кейса", "case conditions"),
}
_QUESTIONS = {
    "defense_duration": (
        r"(?:(?:сколько|как долго) (?:минут )?(?:длится|идёт|идет) защита"
        r"|какова (?:продолжительность|длительность) защиты|how long is (?:the )?defense)"
    ),
    "submission_format": (
        r"(?:какой формат сдачи|в каком формате (?:сдать|сдавать)(?: проект)?"
        r"|what is the submission format)"
    ),
    "tools": (
        r"(?:какие инструменты (?:разрешены|допустимы|можно использовать)"
        r"|which tools are allowed)"
    ),
    "projector": r"(?:(?:есть|будет) ли проектор|is there a projector)",
    "screen": r"(?:(?:есть|будет) ли экран|is there a screen)",
    "rules": r"(?:какой регламент|каков регламент)",
    "case": r"(?:какие условия кейса|каковы условия кейса)",
}


def topic_for(text: str) -> str | None:
    plain = " ".join(text.casefold().strip(" ?!.").split())
    return next(
        (
            k
            for k, labels in _FIELDS.items()
            if plain in labels or re.fullmatch(_QUESTIONS[k], plain)
        ),
        None,
    )


def inspect_documents(
    conn: Connection, project: str, topic: str | None, requirement: str | None
) -> tuple[dict, list, dict | None]:
    case = conn.execute(
        "SELECT id,extraction FROM case_versions WHERE project_id=? ORDER BY version DESC LIMIT 1",
        (project,),
    ).fetchone()
    revision = conn.execute(
        """SELECT id,case_version_id,items FROM requirement_revisions
           WHERE project_id=? AND kind='approved' ORDER BY draft_version DESC LIMIT 1""",
        (project,),
    ).fetchone()
    refs = []
    selected = []
    if revision:
        for item in json.loads(revision[2]):
            if requirement and item["id"] != requirement:
                continue
            if requirement:
                refs.append({"requirement_id": requirement, "revision_id": revision[0]})
            if (
                item.get("origin") == "organizer"
                and item.get("review_status") == "confirmed"
                and item.get("source")
            ):
                selected.append(item)
    versions = {
        "case_version_id": case[0] if case else None,
        "revision_id": revision[0] if revision else None,
    }
    if not topic or not case or (revision and revision[1] != case[0]):
        return versions, refs, None
    data = json.loads(case[1])
    if data["status"] != "ready" or data.get("unreadable_pages"):
        return versions, refs, None
    candidates = {}
    for text, kind, ref in [
        (data["text"], "case", case[0]),
        *((item["source"]["quote"], "requirement", item["id"]) for item in selected),
    ]:
        for line in text.splitlines():
            label, separator, answer = line.strip().partition(":")
            if not separator or label.casefold().strip() not in _FIELDS[topic]:
                continue
            value = " ".join(answer.split())
            if (
                not value
                or len(line) > 1500
                or "?" in line
                or re.search(
                    r"неизвест|уточн|предполож|не указан|пока нет данных|unknown|tbd"
                    r"|to be confirmed|под вопросом|возможно|ожидает|не определ",
                    value,
                    re.I,
                )
            ):
                return versions, refs, None
            try:
                check_material(line)
            except DomainError:
                return versions, refs, None
            candidates[value.casefold().strip(".")] = {
                "text": line.strip(),
                "kind": kind,
                "source_id": ref,
            }
    if len(candidates) != 1:
        return versions, refs, None
    answer = next(iter(candidates.values()))
    if answer["kind"] == "requirement" and not refs:
        refs.append({"requirement_id": answer["source_id"], "revision_id": revision[0]})
    return versions, refs, answer


def versions(conn: Connection, project: str) -> dict:
    current = conn.execute(
        """SELECT
       (SELECT id FROM case_versions WHERE project_id=? ORDER BY version DESC LIMIT 1),
       (SELECT id FROM requirement_revisions WHERE project_id=? AND kind='approved'
           ORDER BY draft_version DESC LIMIT 1)""",
        (project, project),
    ).fetchone()
    return {"case_version_id": current[0], "revision_id": current[1]}
