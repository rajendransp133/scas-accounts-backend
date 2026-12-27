"""Bulk misc fee assignment — owner only. Collecting against the dues it
raises is the ordinary `/payments` flow, open to both roles."""

from typing import Annotated

from fastapi import APIRouter, Depends

from app.core.deps import AdminUser, DbSession
from app.schemas.common import LedgerStatus, Page, PageParams
from app.schemas.misc_charges import (
    MiscAssignmentIn,
    MiscAssignmentResult,
    MiscAssignmentRow,
    MiscAssignmentStudentRow,
    StudentTargetFilters,
    TargetStudentRow,
)
from app.schemas.receipts import CancelRequest
from app.services import misc_charges

router = APIRouter(prefix="/misc-assignments", tags=["misc-assignments"])

PageDep = Annotated[PageParams, Depends()]


@router.get("", response_model=Page[MiscAssignmentRow])
def list_assignments(db: DbSession, _: AdminUser, pp: PageDep):
    return misc_charges.list_misc_assignments(db, pp)


# A POST because the filters are arrays — awkward in a query string.
@router.post("/preview", response_model=Page[TargetStudentRow])
def preview(body: StudentTargetFilters, db: DbSession, _: AdminUser, pp: PageDep):
    return misc_charges.preview_targets(db, body, pp)


@router.post("", response_model=MiscAssignmentResult, status_code=201)
def assign(body: MiscAssignmentIn, db: DbSession, user: AdminUser):
    assignment, count = misc_charges.assign_misc_fee(
        db,
        misc_fee_type_code=body.misc_fee_type_code,
        amount=body.amount,
        due_date=body.due_date,
        note=body.note,
        filters=body.filters,
        exclude_student_ids=body.exclude_student_ids,
        actor_id=user.id,
    )
    return MiscAssignmentResult(
        id=assignment.id, student_count=count, total_amount=assignment.amount * count
    )


@router.get("/{assignment_id}/students", response_model=Page[MiscAssignmentStudentRow])
def assignment_students(
    assignment_id: str,
    db: DbSession,
    _: AdminUser,
    pp: PageDep,
    payment_status: LedgerStatus | None = None,
):
    return misc_charges.assignment_students(db, assignment_id, pp, payment_status)


@router.post("/{assignment_id}/cancel", status_code=204)
def cancel(assignment_id: str, body: CancelRequest, db: DbSession, user: AdminUser) -> None:
    misc_charges.cancel_misc_assignment(db, assignment_id, body.reason, user.id)
