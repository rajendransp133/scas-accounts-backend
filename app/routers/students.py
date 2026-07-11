from fastapi import APIRouter

from app.core.deps import CurrentUser, DbSession
from app.schemas.reports import PendingFees
from app.schemas.students import (
    AdmitRequest,
    BulkResult,
    BulkStudentsRequest,
    DropoutRequest,
    PersonalDetails,
    ReasonRequest,
    Student,
    StudentDetail,
    StudentListRow,
)
from app.services import lifecycle, queries

router = APIRouter(tags=["students"])


@router.get("/students", response_model=list[StudentListRow])
def list_students(
    db: DbSession,
    _: CurrentUser,
    search: str | None = None,
    dept_id: str | None = None,
    course_id: str | None = None,
    batch_id: str | None = None,
    status: str | None = None,
):
    return queries.list_students(
        db,
        search=search,
        dept_id=dept_id,
        course_id=course_id,
        batch_id=batch_id,
        status=status,
    )


# Declared before /students/{student_id} so "promote" is never parsed as an id.
@router.post("/students/promote", response_model=BulkResult)
def promote(body: BulkStudentsRequest, db: DbSession, user: CurrentUser):
    return BulkResult(count=lifecycle.promote_students(db, body.student_ids, user.id))


@router.post("/students/graduate", response_model=BulkResult)
def graduate(body: BulkStudentsRequest, db: DbSession, user: CurrentUser):
    return BulkResult(count=lifecycle.graduate_students(db, body.student_ids, user.id))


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


@router.post("/admissions", response_model=Student, status_code=201)
def admit(body: AdmitRequest, db: DbSession, _: CurrentUser):
    return lifecycle.admit_student(db, body.model_dump())
