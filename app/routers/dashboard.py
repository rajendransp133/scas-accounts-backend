from datetime import date

from fastapi import APIRouter

from app.core.deps import AdminUser, CurrentUser, DbSession
from app.schemas.dashboard import AuditLogRow, Dashboard, Progress
from app.services import queries

router = APIRouter(tags=["dashboard"])


@router.get("/dashboard", response_model=Dashboard)
def dashboard(db: DbSession, _: CurrentUser):
    return queries.dashboard(db)


@router.get("/progress", response_model=Progress)
def progress(db: DbSession, _: AdminUser):
    """Owner-only management dashboard."""
    return queries.progress(db)


@router.get("/audit-log", response_model=list[AuditLogRow])
def audit_log(
    db: DbSession,
    _: AdminUser,
    action: str | None = None,
    actor_id: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    search: str | None = None,
):
    """Owner-only."""
    return queries.audit_log(
        db,
        action=action,
        actor_id=actor_id,
        date_from=date_from,
        date_to=date_to,
        search=search,
    )
