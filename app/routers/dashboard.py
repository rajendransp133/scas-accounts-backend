from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends

from app.core.deps import AdminUser, DbSession
from app.schemas.common import Page, PageParams
from app.schemas.dashboard import AuditLogRow, Progress
from app.services import queries

# The old GET /dashboard endpoint is gone with the Dashboard page — the owner's
# /progress view is the one overview that remains.
router = APIRouter(tags=["dashboard"])


@router.get("/progress", response_model=Progress)
def progress(db: DbSession, _: AdminUser):
    """Owner-only management dashboard."""
    return queries.progress(db)


@router.get("/audit-log", response_model=Page[AuditLogRow])
def audit_log(
    db: DbSession,
    _: AdminUser,
    pp: Annotated[PageParams, Depends()],
    action: str | None = None,
    actor_id: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    search: str | None = None,
):
    """Owner-only."""
    return queries.audit_log(
        db,
        pp,
        action=action,
        actor_id=actor_id,
        date_from=date_from,
        date_to=date_to,
        search=search,
    )
