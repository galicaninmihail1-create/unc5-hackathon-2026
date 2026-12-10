"""Authenticated endpoints for snapshot, polling, focus and inbox."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from backend.api.auth import Auth, CookieToken, CurrentUser, require_csrf
from backend.api.hako import Key
from backend.api.planning import ERRORS, Planning
from backend.api.sync_models import (
    Cursor,
    DecisionSummary,
    EventPage,
    FocusWrite,
    MarkedRead,
    MarkRead,
    NotificationPage,
    NotificationSettings,
    NotificationSettingsWrite,
    Snapshot,
    UnreadCount,
)
from backend.api.work_models import PublishedFocus
from backend.services import notifications, sync_feed


def require_membership(project_id: str, user: CurrentUser, auth: Auth) -> None:
    auth.project_role(user.id, project_id)


router = APIRouter(responses=ERRORS)
projects = APIRouter(
    prefix="/projects/{project_id}",
    tags=["synchronization"],
    dependencies=[Depends(require_membership)],
)
inbox = APIRouter(prefix="/notifications", tags=["notifications"])
Limit = Annotated[int, Query(ge=1, le=100)]


@projects.get("/snapshot", response_model=Snapshot)
def get_snapshot(
    project_id: str, user: CurrentUser, token: CookieToken, planning: Planning
) -> dict:
    with planning.database.transaction() as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        return sync_feed.snapshot(repo, planning.settings, project_id, user.id)


@projects.get("/events", response_model=EventPage)
def get_events(
    project_id: str,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
    after: Cursor | None = None,
    limit: Limit = 30,
) -> dict:
    with auth.database.transaction() as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        return sync_feed.feed(repo.connection, project_id, user.id, after, limit)


@projects.get("/decisions", response_model=list[DecisionSummary])
def get_decisions(
    project_id: str,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
    limit: Limit = 30,
    offset: Annotated[int, Query(ge=0, le=10000)] = 0,
) -> list:
    with auth.database.transaction() as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        return sync_feed.decision_history(repo.connection, project_id, user.id, limit, offset)


@projects.put("/work-focus", response_model=PublishedFocus, dependencies=[Depends(require_csrf)])
def put_focus(
    project_id: str,
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
    key: Key,
    body: FocusWrite,
) -> dict:
    with auth.database.transaction(write=True) as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        return sync_feed.write_focus(
            repo.connection,
            project_id,
            user.id,
            body.expected_version,
            str(body.task_id) if body.task_id else None,
            key,
        )


@inbox.get("", response_model=NotificationPage)
def get_notifications(
    user: CurrentUser,
    token: CookieToken,
    auth: Auth,
    project_id: UUID | None = None,
    unread_only: bool = False,
    after: Cursor | None = None,
    limit: Limit = 30,
) -> dict:
    project = str(project_id) if project_id else None
    with auth.database.transaction() as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        if project:
            sync_feed.scope_for(repo.connection, project, user.id)
        return notifications.list_notifications(
            repo.connection, user.id, project, unread_only, after, limit
        )


@inbox.get("/unread-count", response_model=UnreadCount)
def count_notifications(
    user: CurrentUser, token: CookieToken, auth: Auth, project_id: UUID | None = None
) -> dict:
    project = str(project_id) if project_id else None
    with auth.database.transaction() as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        if project:
            sync_feed.scope_for(repo.connection, project, user.id)
        return {"unread_count": notifications.unread_count(repo.connection, user.id, project)}


@inbox.post("/read-through", response_model=MarkedRead, dependencies=[Depends(require_csrf)])
def mark_through(user: CurrentUser, token: CookieToken, auth: Auth, body: MarkRead) -> dict:
    with auth.database.transaction(write=True) as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        return notifications.read_through(repo.connection, user.id, body.read_through)


@inbox.post(
    "/{notification_id}/read", response_model=MarkedRead, dependencies=[Depends(require_csrf)]
)
def mark_one(notification_id: UUID, user: CurrentUser, token: CookieToken, auth: Auth) -> dict:
    with auth.database.transaction(write=True) as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        return notifications.read_one(repo.connection, user.id, str(notification_id))


@inbox.get("/settings", response_model=NotificationSettings)
def get_settings(user: CurrentUser, token: CookieToken, auth: Auth) -> dict:
    with auth.database.transaction() as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        return notifications.preferences(repo.connection, user.id)


@inbox.put("/settings", response_model=NotificationSettings, dependencies=[Depends(require_csrf)])
def put_settings(
    user: CurrentUser, token: CookieToken, auth: Auth, body: NotificationSettingsWrite
) -> dict:
    with auth.database.transaction(write=True) as repo:
        sync_feed.authenticate(repo.connection, user.id, token)
        return notifications.save_preferences(
            repo.connection, user.id, body.expected_version, body.disabled_types, body.frequency
        )


router.include_router(projects)
router.include_router(inbox)
