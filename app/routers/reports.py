from datetime import date

from fastapi import APIRouter

from app.core.deps import CurrentUser, DbSession
from app.schemas.reports import CollectionsReport, FeePreview, FeeStatusReport
from app.services import queries

router = APIRouter(prefix="/reports", tags=["reports"])


@router.get("/fee-status", response_model=FeeStatusReport)
def fee_status(
    db: DbSession,
    _: CurrentUser,
    student_id: str | None = None,
    dept_id: str | None = None,
    course_id: str | None = None,
    batch_id: str | None = None,
    semester: int | None = None,
    payment_status: str | None = None,
    # Omitted means every student status — a dropout or a graduate who still owes
    # money must surface here, so this must NOT default to active-only.
    student_status: str | None = None,
):
    return queries.fee_status(
        db,
        student_id=student_id,
        dept_id=dept_id,
        course_id=course_id,
        batch_id=batch_id,
        semester=semester,
        payment_status=payment_status,
        student_status=student_status,
    )


@router.get("/collections", response_model=CollectionsReport)
def collections(
    db: DbSession,
    _: CurrentUser,
    date_from: date | None = None,
    date_to: date | None = None,
    mode: str | None = None,
    batch_id: str | None = None,
    kind: str | None = None,
):
    return queries.collections(
        db,
        date_from=date_from,
        date_to=date_to,
        mode=mode,
        batch_id=batch_id,
        kind=kind,
    )


@router.get("/fee-preview", response_model=FeePreview)
def fee_preview(batch_id: str, db: DbSession, _: CurrentUser):
    return queries.fee_preview(db, batch_id)
