"""Restrict workspace modifications to the active project lifecycle."""

from collections.abc import AsyncIterator
from uuid import UUID

from fastapi import Request

from backend.api.auth import _cookie_name
from backend.database.store import project_write_scope

PROJECT_PREFIX = "/api/v1/projects/{project_id}"
_WORK_SECTIONS = {
    "artifacts",
    "backlog",
    "case",
    "ceremonies",
    "coach",
    "concepts",
    "event",
    "lobby",
    "mentor",
    "mini-dialogues",
    "passport",
    "plan",
    "practice",
    "proposals",
    "requirements",
    "results",
    "sprints",
    "tasks",
    "technical-workspace",
    "work-focus",
    "work-packages",
    "work-support",
    "working-roles",
}


def _work(path):
    if not path or path.lstrip("/").partition("/")[0] in _WORK_SECTIONS:
        return True
    return (
        path in {"/defense/practice", "/defense/participation"}
        or path.endswith("/guided-answer")
        or path.startswith("/discussions/")
        and path.endswith(("/answer", "/summary-answer"))
    )


_AUTHORIZED_WITHDRAWALS = {
    ("DELETE", ""),
    ("POST", "/data/exports"),  # read-only snapshot, authorized again at download
    ("DELETE", "/data/exports/{export_id}"),
    ("DELETE", "/data/personal-history"),
    ("DELETE", "/work-packages/{package_id}"),
    ("DELETE", "/invitations/{invitation_id}"),
    ("DELETE", "/members/{member_id}"),
    ("POST", "/leave"),
    ("POST", "/discussions/{group_id}/departures"),
    ("POST", "/shared-excerpts/{excerpt_id}/revocations"),
    ("POST", "/external-processing/project/revocation"),
    ("POST", "/external-processing/operations/revocation"),
    ("POST", "/external-processing/dialogue/project/revocation"),
    ("POST", "/discussion-disputes/{dispute_id}/actions"),
    ("POST", "/discussion-disputes/{dispute_id}/recusals"),
    ("POST", "/defense/epilogue/restore"),
    # The service limits these two paths to an archive restoration in the same write transaction.
    ("POST", "/governance/proposals/{proposal_id}/votes"),
    ("POST", "/governance/proposals/{proposal_id}/finalize"),
}


async def _withdrawal(request: Request, path: str) -> bool:
    if (request.method, path) in _AUTHORIZED_WITHDRAWALS:
        return True
    if path == "/defense/participation" and request.method == "PUT":
        try:
            choice = await request.json()
        except ValueError:
            return False
        return isinstance(choice, dict) and choice.get("willing") is False
    if request.method != "POST":
        return False
    if path == "/governance/delegations/{delegation_id}/{action}":
        return request.path_params.get("action") == "revoke"
    if path not in {
        "/memory/{memory_id}/decisions",
        "/external-processing/consent",
        "/external-processing/operations/consent",
        "/external-processing/projections/{job_id}",
        "/external-processing/dialogue/consent",
        "/governance/proposals",
    }:
        return False
    try:
        body = await request.json()
    except ValueError:
        return False
    if not isinstance(body, dict):
        return False
    if path == "/memory/{memory_id}/decisions":
        return body.get("action") in ("revoke", "exclude")
    if path == "/governance/proposals":
        return body.get("decision_kind") == "archive_project"
    return body.get("allow") is False


async def require_project_write_scope(request: Request) -> AsyncIterator[None]:
    path = getattr(request.scope.get("route"), "path", "")
    if (
        request.method in {"GET", "HEAD", "OPTIONS"}
        or not path.startswith(PROJECT_PREFIX)
        or await _withdrawal(request, path[len(PROJECT_PREFIX) :])
    ):
        yield
        return
    try:
        project = str(UUID(request.path_params["project_id"]))
    except (ValueError, KeyError):
        yield
        return
    scope = project_write_scope.set(
        (project, request.cookies.get(_cookie_name(request)), _work(path[len(PROJECT_PREFIX) :]))
    )
    try:
        yield
    finally:
        project_write_scope.reset(scope)
