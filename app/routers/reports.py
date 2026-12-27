from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.core.deps import AdminUser, CurrentUser, DbSession
from app.schemas.common import Page, PageParams
from app.schemas.reports import (
    CollectionsReport,
    CollectionsSummary,
    CollectionsToday,
    FeePreview,
    FeeStatusReport,
    TeacherReferralReport,
    TeacherReferralStudentRow,
)
from app.services import queries

router = APIRouter(prefix="/reports", tags=["reports"])


@router.get("/fee-status", response_model=FeeStatusReport)
def fee_status(
    db: DbSession,
    _: CurrentUser,
    pp: Annotated[PageParams, Depends()],
    student_id: str | None = None,
    # Repeatable (?dept_id=a&dept_id=b) — a single value still works the same way.
    dept_id: list[str] | None = Query(default=None),
    course_id: list[str] | None = Query(default=None),
    batch_id: list[str] | None = Query(default=None),
    semester: list[int] | None = Query(default=None),
    payment_status: str | None = None,
    # Omitted means every student status — a dropout or a graduate who still owes
    # money must surface here, so this must NOT default to active-only.
    student_status: str | None = None,
    ref_teacher_id: str | None = None,
    search: str | None = None,
    # Narrow to misc-assignment dues of these misc fee types.
    misc_fee_type: list[str] | None = Query(default=None),
):
    return queries.fee_status(
        db,
        pp,
        student_id=student_id,
        dept_id=dept_id,
        course_id=course_id,
        batch_id=batch_id,
        semester=semester,
        payment_status=payment_status,
        student_status=student_status,
        ref_teacher_id=ref_teacher_id,
        search=search,
        misc_fee_type=misc_fee_type,
    )


@router.get("/teacher-referrals", response_model=TeacherReferralReport)
def teacher_referrals(
    db: DbSession,
    _: CurrentUser,
    pp: Annotated[PageParams, Depends()],
    # dept_id filters the TEACHER's department (matching the teachers master);
    # course/batch/status filters narrow which referred students are counted.
    dept_id: list[str] | None = Query(default=None),
    course_id: list[str] | None = Query(default=None),
    batch_id: list[str] | None = Query(default=None),
    student_status: str | None = None,
    payment_status: str | None = None,
    search: str | None = None,
):
    return queries.teacher_referrals(
        db,
        pp,
        dept_id=dept_id,
        course_id=course_id,
        batch_id=batch_id,
        student_status=student_status,
        payment_status=payment_status,
        search=search,
    )


@router.get(
    "/teacher-referrals/{teacher_id}/students",
    response_model=Page[TeacherReferralStudentRow],
)
def teacher_referral_students(
    teacher_id: str,
    db: DbSession,
    _: CurrentUser,
    pp: Annotated[PageParams, Depends()],
    course_id: list[str] | None = Query(default=None),
    batch_id: list[str] | None = Query(default=None),
    student_status: str | None = None,
    payment_status: str | None = None,
):
    return queries.teacher_referral_students(
        db,
        pp,
        teacher_id,
        course_id=course_id,
        batch_id=batch_id,
        student_status=student_status,
        payment_status=payment_status,
    )


@router.get("/collections", response_model=CollectionsReport)
def collections(
    db: DbSession,
    _: CurrentUser,
    pp: Annotated[PageParams, Depends()],
    date_from: date | None = None,
    date_to: date | None = None,
    mode: str | None = None,
    dept_id: list[str] | None = Query(default=None),
    course_id: list[str] | None = Query(default=None),
    batch_id: list[str] | None = Query(default=None),
    semester: list[int] | None = Query(default=None),
    kind: str | None = None,
    # Narrow each kind to some of its types; a kind with no list is unrestricted.
    fee_type: list[str] | None = Query(default=None),
    misc_fee_type: list[str] | None = Query(default=None),
    search: str | None = None,
):
    return queries.collections(
        db,
        pp,
        date_from=date_from,
        date_to=date_to,
        mode=mode,
        dept_id=dept_id,
        course_id=course_id,
        batch_id=batch_id,
        semester=semester,
        kind=kind,
        fee_type=fee_type,
        misc_fee_type=misc_fee_type,
        search=search,
    )


@router.get("/collections-summary", response_model=CollectionsSummary)
def collections_summary(
    db: DbSession,
    _: AdminUser,
    group_by: str = "day",
    date_from: date | None = None,
    date_to: date | None = None,
    mode: str | None = None,
):
    """The owner's at-a-glance Collections page: headline totals over the
    unfiltered books plus the filtered set grouped by day/month/semester/year/
    batch — aggregated in SQL rather than in the browser. Owner-only: the
    month/year picture is confidential; accounts staff get /collections-today."""
    return queries.collections_summary(
        db, group_by=group_by, date_from=date_from, date_to=date_to, mode=mode
    )


@router.get("/collections-today", response_model=CollectionsToday)
def collections_today(db: DbSession, _: CurrentUser):
    """Today's and this week's collection totals — the accounts-staff view."""
    return queries.collections_today(db)


@router.get("/fee-preview", response_model=FeePreview)
def fee_preview(batch_id: str, db: DbSession, _: CurrentUser):
    return queries.fee_preview(db, batch_id)
