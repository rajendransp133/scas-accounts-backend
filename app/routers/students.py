from typing import Annotated

from fastapi import APIRouter, Depends

from app.core.deps import CurrentUser, DbSession
from app.core.errors import ApiError
from app.schemas.common import Page, PageParams
from app.schemas.reports import PendingFees
from app.schemas.students import (
    AdmitRequest,
    AdvanceRequest,
    AdvanceResult,
    BulkResult,
    BulkStudentsRequest,
    DropoutRequest,
    PersonalDetails,
    ReadmitRequest,
    ReasonRequest,
    Student,
    StudentDetail,
    StudentListRow,
    TransferPreview,
    TransferRequest,
    TransferResult,
)
from app.services import lifecycle, queries, transfers

router = APIRouter(tags=["students"])


@router.get("/students", response_model=Page[StudentListRow])
def list_students(
    db: DbSession,
    _: CurrentUser,
    pp: Annotated[PageParams, Depends()],
    search: str | None = None,
    dept_id: str | None = None,
    course_id: str | None = None,
    batch_id: str | None = None,
    status: str | None = None,
    ref_teacher_id: str | None = None,
):
    return queries.list_students(
        db,
        pp,
        search=search,
        dept_id=dept_id,
        course_id=course_id,
        batch_id=batch_id,
        status=status,
        ref_teacher_id=ref_teacher_id,
    )


# Declared before /students/{student_id} so "promote" is never parsed as an id.
@router.post("/students/promote", response_model=BulkResult)
def promote(body: BulkStudentsRequest, db: DbSession, user: CurrentUser):
    return BulkResult(count=lifecycle.promote_students(db, body.student_ids, user.id))


@router.post("/students/graduate", response_model=BulkResult)
def graduate(body: BulkStudentsRequest, db: DbSession, user: CurrentUser):
    return BulkResult(count=lifecycle.graduate_students(db, body.student_ids, user.id))


# The merged promote-or-graduate workflow: each student advances however
# their course calls for, unless unpaid dues divert them into a dropout.
@router.post("/students/advance", response_model=AdvanceResult)
def advance(body: AdvanceRequest, db: DbSession, user: CurrentUser):
    # Promoting over pending fees is the owner's call; the service trusts this guard.
    if body.dues_overrides and user.role != "admin":
        raise ApiError("Only the owner can promote students with pending fees.", status_code=403)
    overrides = {o.student_id: o.model_dump() for o in body.dues_overrides}
    return AdvanceResult(
        **lifecycle.advance_students(db, body.student_ids, user.id, overrides)
    )


@router.get("/students/{student_id}", response_model=StudentDetail)
def student_detail(student_id: str, db: DbSession, _: CurrentUser):
    return queries.student_detail(db, student_id)


@router.get("/students/{student_id}/pending", response_model=PendingFees)
def pending(student_id: str, db: DbSession, _: CurrentUser):
    return queries.pending_fees(db, student_id)


@router.patch("/students/{student_id}", response_model=Student)
def update_details(
    student_id: str, body: PersonalDetails, db: DbSession, user: CurrentUser
):
    # exclude_unset so an omitted field means "leave it alone", while an explicit
    # null means "clear it" — the edit form relies on the difference.
    patch = body.model_dump(exclude_unset=True)
    return lifecycle.update_student_details(db, student_id, patch, user.id)


@router.post("/students/{student_id}/confirm", response_model=Student)
def confirm(student_id: str, db: DbSession, _: CurrentUser):
    return lifecycle.confirm_admission(db, student_id)


@router.post("/students/{student_id}/cancel-admission", response_model=Student)
def cancel_admission(
    student_id: str, body: ReasonRequest, db: DbSession, user: CurrentUser
):
    return lifecycle.cancel_admission(db, student_id, body.reason, user.id)


@router.post("/students/{student_id}/dropout", response_model=Student)
def dropout(student_id: str, body: DropoutRequest, db: DbSession, user: CurrentUser):
    return lifecycle.initiate_dropout(
        db,
        student_id,
        body.reason,
        [w.model_dump() for w in body.waivers],
        user.id,
    )


@router.post("/students/{student_id}/readmit", response_model=Student)
def readmit(student_id: str, body: ReadmitRequest, db: DbSession, user: CurrentUser):
    return lifecycle.readmit_student(
        db,
        student_id,
        body.new_batch_id,
        body.semester_number,
        body.reason_id,
        body.note,
        user.id,
    )


@router.get("/students/{student_id}/transfer-preview", response_model=TransferPreview)
def transfer_preview(
    student_id: str, db: DbSession, _: CurrentUser, target_batch_id: str, semester_number: int
):
    return transfers.preview_transfer(db, student_id, target_batch_id, semester_number)


@router.post("/students/{student_id}/transfer", response_model=TransferResult)
def transfer(student_id: str, body: TransferRequest, db: DbSession, user: CurrentUser):
    return transfers.transfer_student(
        db,
        student_id,
        body.target_batch_id,
        body.semester_number,
        body.reason_id,
        body.note,
        user.id,
    )


@router.post("/admissions", response_model=Student, status_code=201)
def admit(body: AdmitRequest, db: DbSession, _: CurrentUser):
    return lifecycle.admit_student(db, body.model_dump())
