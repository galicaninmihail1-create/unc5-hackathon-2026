"""Read the project through one consistent SQLite snapshot."""

from typing import Annotated

from fastapi import APIRouter, Query, Request

from backend.api.auth import CookieToken, CurrentUser
from backend.api.planning import ERRORS
from backend.api.work_models import BoardFilter, WorkState
from backend.services.work_state import read_work_state

router = APIRouter(prefix="/projects/{project_id}", tags=["work"], responses=ERRORS)


@router.get("/work-state", response_model=WorkState)
def get_work_state(
    project_id: str,
    request: Request,
    user: CurrentUser,
    token: CookieToken,
    filters: Annotated[BoardFilter, Query()],
) -> dict:
    planning = request.app.state.planning
    return read_work_state(
        planning.database, planning.settings, project_id, user.id, token, filters
    )
