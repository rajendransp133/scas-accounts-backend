"""Reference data. Departments / courses / batches are open to both roles;
fee structures and users are owner-only."""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy import Select, func, select
from sqlalchemy.exc import IntegrityError

from app.core.deps import AdminUser, CurrentUser, DbSession
from app.core.errors import ApiError
from app.core.ids import uid
from app.core.security import hash_password
from app.models import (
    AcademicBatch,
    Course,
    Department,
    FeeStructure,
    FeeTypeDef,
    MiscFeeType,
    Reason,
    Student,
    Teacher,
    User,
)
from app.models.enums import MISC_CHARGE_FEE_TYPE
from app.schemas import masters as s
from app.schemas.common import Page, PageParams, page_of
from app.schemas.students import BulkResult
from app.services.fees import apply_fee_college_wide, bulk_upsert_fee_structures
from app.services.lifecycle import generate_roll_numbers

router = APIRouter(tags=["masters"])

PageDep = Annotated[PageParams, Depends()]


def _guard_unique(db: DbSession, message: str) -> None:
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise ApiError(message, status_code=409) from exc


def _page_scalars(db: DbSession, stmt: Select, pp: PageParams) -> dict:
    """Count + page a single-entity select — the shape of every masters list."""
    total = db.execute(
        select(func.count()).select_from(stmt.order_by(None).subquery())
    ).scalar_one()
    items = db.execute(stmt.offset(pp.offset).limit(pp.page_size)).scalars().all()
    return page_of(list(items), total, pp)


# --- departments ---------------------------------------------------------

@router.get("/departments", response_model=Page[s.Department])
def list_departments(db: DbSession, _: CurrentUser, pp: PageDep):
    return _page_scalars(db, select(Department).order_by(Department.name), pp)


@router.post("/departments", response_model=s.Department, status_code=201)
def create_department(body: s.DepartmentIn, db: DbSession, _: CurrentUser):
    row = Department(id=uid(), **body.model_dump())
    db.add(row)
    _guard_unique(db, f"A department with code '{body.code}' already exists.")
    return row


@router.put("/departments/{dept_id}", response_model=s.Department)
def update_department(dept_id: str, body: s.DepartmentIn, db: DbSession, _: CurrentUser):
    row = db.get(Department, dept_id)
    if row is None:
        raise ApiError("Department not found.", status_code=404)
    for k, v in body.model_dump().items():
        setattr(row, k, v)
    _guard_unique(db, f"A department with code '{body.code}' already exists.")
    return row


# --- teachers --------------------------------------------------------------
# Open to both roles like the academic masters — accounts staff runs
# admissions, and every admission names a reference teacher.

def _teacher_out(t: Teacher, dept_name: str) -> dict:
    return {
        "id": t.id,
        "dept_id": t.dept_id,
        "name": t.name,
        "phone": t.phone,
        "dept_name": dept_name,
    }


@router.get("/teachers", response_model=Page[s.Teacher])
def list_teachers(db: DbSession, _: CurrentUser, pp: PageDep, dept_id: str | None = None):
    stmt = (
        select(Teacher, Department.name)
        .join(Department, Teacher.dept_id == Department.id)
        .order_by(Teacher.name)
    )
    if dept_id:
        stmt = stmt.where(Teacher.dept_id == dept_id)
    total = db.execute(
        select(func.count()).select_from(stmt.order_by(None).subquery())
    ).scalar_one()
    items = [
        _teacher_out(t, dept_name)
        for t, dept_name in db.execute(stmt.offset(pp.offset).limit(pp.page_size)).all()
    ]
    return page_of(items, total, pp)


@router.post("/teachers", response_model=s.Teacher, status_code=201)
def create_teacher(body: s.TeacherIn, db: DbSession, _: CurrentUser):
    dept = db.get(Department, body.dept_id)
    if dept is None:
        raise ApiError("Unknown department.", status_code=404)
    row = Teacher(id=uid(), **body.model_dump())
    db.add(row)
    db.flush()
    return _teacher_out(row, dept.name)


@router.put("/teachers/{teacher_id}", response_model=s.Teacher)
def update_teacher(teacher_id: str, body: s.TeacherIn, db: DbSession, _: CurrentUser):
    row = db.get(Teacher, teacher_id)
    if row is None:
        raise ApiError("Teacher not found.", status_code=404)
    dept = db.get(Department, body.dept_id)
    if dept is None:
        raise ApiError("Unknown department.", status_code=404)
    for k, v in body.model_dump().items():
        setattr(row, k, v)
    db.flush()
    return _teacher_out(row, dept.name)


# --- courses -------------------------------------------------------------

@router.get("/courses", response_model=Page[s.Course])
def list_courses(db: DbSession, _: CurrentUser, pp: PageDep, dept_id: str | None = None):
    stmt = select(Course).order_by(Course.name)
    if dept_id:
        stmt = stmt.where(Course.dept_id == dept_id)
    return _page_scalars(db, stmt, pp)


@router.post("/courses", response_model=s.Course, status_code=201)
def create_course(body: s.CourseIn, db: DbSession, _: CurrentUser):
    if db.get(Department, body.dept_id) is None:
        raise ApiError("Unknown department.", status_code=404)
    row = Course(id=uid(), **body.model_dump())
    db.add(row)
    _guard_unique(db, f"A course with code '{body.code}' already exists.")
    return row


@router.put("/courses/{course_id}", response_model=s.Course)
def update_course(course_id: str, body: s.CourseIn, db: DbSession, _: CurrentUser):
    row = db.get(Course, course_id)
    if row is None:
        raise ApiError("Course not found.", status_code=404)
    for k, v in body.model_dump().items():
        setattr(row, k, v)
    _guard_unique(db, f"A course with code '{body.code}' already exists.")
    return row


# --- batches -------------------------------------------------------------

def _batch_out(b: AcademicBatch, student_count: int) -> dict:
    return {
        "id": b.id,
        "course_id": b.course_id,
        "batch_name": b.batch_name,
        "start_year": b.start_year,
        "end_year": b.end_year,
        "student_count": student_count,
    }


@router.get("/batches", response_model=Page[s.AcademicBatch])
def list_batches(db: DbSession, _: CurrentUser, pp: PageDep, course_id: str | None = None):
    # student_count rides along so the Academic Structure page never has to
    # download the whole student table just to show per-batch headcounts.
    stmt = (
        select(AcademicBatch, func.count(Student.id))
        .outerjoin(Student, Student.batch_id == AcademicBatch.id)
        .group_by(AcademicBatch.id)
        .order_by(AcademicBatch.start_year.desc())
    )
    if course_id:
        stmt = stmt.where(AcademicBatch.course_id == course_id)
    total = db.execute(
        select(func.count()).select_from(stmt.order_by(None).subquery())
    ).scalar_one()
    items = [
        _batch_out(b, n)
        for b, n in db.execute(stmt.offset(pp.offset).limit(pp.page_size)).all()
    ]
    return page_of(items, total, pp)


def _derive_batch_fields(course: Course, start_year: int) -> dict:
    """`end_year` and `batch_name` are never typed in — they follow the
    course's `duration_years`, so a batch can never drift out of sync with the
    programme length it was created for."""
    end_year = start_year + course.duration_years
    return {
        "start_year": start_year,
        "end_year": end_year,
        "batch_name": f"{start_year}-{end_year}",
    }


@router.post("/batches", response_model=s.AcademicBatch, status_code=201)
def create_batch(body: s.BatchIn, db: DbSession, _: CurrentUser):
    course = db.get(Course, body.course_id)
    if course is None:
        raise ApiError("Unknown course.", status_code=404)
    row = AcademicBatch(
        id=uid(), course_id=course.id, **_derive_batch_fields(course, body.start_year)
    )
    db.add(row)
    db.flush()
    return _batch_out(row, 0)  # brand-new batch — nobody is in it yet


@router.put("/batches/{batch_id}", response_model=s.AcademicBatch)
def update_batch(batch_id: str, body: s.BatchIn, db: DbSession, _: CurrentUser):
    row = db.get(AcademicBatch, batch_id)
    if row is None:
        raise ApiError("Batch not found.", status_code=404)
    course = db.get(Course, body.course_id)
    if course is None:
        raise ApiError("Unknown course.", status_code=404)
    row.course_id = course.id
    for k, v in _derive_batch_fields(course, body.start_year).items():
        setattr(row, k, v)
    db.flush()
    count = db.execute(
        select(func.count()).select_from(Student).where(Student.batch_id == row.id)
    ).scalar_one()
    return _batch_out(row, count)


@router.post("/batches/{batch_id}/generate-roll-numbers", response_model=BulkResult)
def generate_batch_roll_numbers(batch_id: str, db: DbSession, user: CurrentUser):
    """Alphabetical the first time a batch is rolled; admission order (by
    `admitted_on`) on every run after that, so new joiners take the next
    numbers rather than being re-sorted into the middle of an already-rolled
    class."""
    return BulkResult(count=generate_roll_numbers(db, batch_id, user.id))


# --- fee types (list open to both roles; only the owner edits them) -----

@router.get("/fee-types", response_model=Page[s.FeeTypeDef])
def list_fee_types(db: DbSession, _: CurrentUser, pp: PageDep):
    return _page_scalars(db, select(FeeTypeDef).order_by(FeeTypeDef.label), pp)


@router.post("/fee-types", response_model=s.FeeTypeDef, status_code=201)
def create_fee_type(body: s.FeeTypeIn, db: DbSession, _: AdminUser):
    row = FeeTypeDef(
        code=body.code, label=body.label, is_one_time=body.is_one_time, protected=False
    )
    db.add(row)
    _guard_unique(db, f"A fee type with code '{body.code}' already exists.")
    return row


@router.put("/fee-types/{code}", response_model=s.FeeTypeDef)
def update_fee_type(code: str, body: s.FeeTypeUpdate, db: DbSession, _: AdminUser):
    row = db.get(FeeTypeDef, code)
    if row is None:
        raise ApiError("Fee type not found.", status_code=404)
    # `admission` / `dropout_processing` are hard-coded as one-time in
    # services/lifecycle.py — flipping the flag here would desync the two.
    if row.protected and body.is_one_time != row.is_one_time:
        raise ApiError(f"'{code}' is a built-in fee type — its one-time flag cannot change.")
    row.label = body.label
    row.is_one_time = body.is_one_time
    db.flush()
    return row


# --- misc fee types (open to both roles) --------------------------------
# The purposes a misc receipt can be issued for. Unlike ladder fee types,
# accounts staff define these too — a new fine category shouldn't wait on the
# owner. No DELETE: receipts reference codes, and nothing is ever hard-deleted.

@router.get("/misc-fee-types", response_model=Page[s.MiscFeeTypeDef])
def list_misc_fee_types(db: DbSession, _: CurrentUser, pp: PageDep):
    return _page_scalars(db, select(MiscFeeType).order_by(MiscFeeType.label), pp)


@router.post("/misc-fee-types", response_model=s.MiscFeeTypeDef, status_code=201)
def create_misc_fee_type(body: s.MiscFeeTypeIn, db: DbSession, _: CurrentUser):
    row = MiscFeeType(code=body.code, label=body.label)
    db.add(row)
    _guard_unique(db, f"A misc fee type with code '{body.code}' already exists.")
    return row


@router.put("/misc-fee-types/{code}", response_model=s.MiscFeeTypeDef)
def update_misc_fee_type(code: str, body: s.MiscFeeTypeUpdate, db: DbSession, _: CurrentUser):
    row = db.get(MiscFeeType, code)
    if row is None:
        raise ApiError("Misc fee type not found.", status_code=404)
    # Existing receipts keep their fee_label snapshot — a label edit only
    # affects receipts issued from here on.
    row.label = body.label
    db.flush()
    return row


# --- reasons (owner-defined dropdowns) ------------------------------------
# Anyone can read them to fill a form; only the owner shapes the lists. No
# DELETE: audit entries snapshot the label, and a reason is deactivated instead.

@router.get("/reasons", response_model=Page[s.ReasonDef])
def list_reasons(
    db: DbSession,
    _: CurrentUser,
    pp: PageDep,
    kind: s.ReasonKind | None = None,
    include_inactive: bool = False,
):
    stmt = select(Reason).order_by(Reason.kind, Reason.label)
    if kind:
        stmt = stmt.where(Reason.kind == kind)
    if not include_inactive:
        stmt = stmt.where(Reason.active.is_(True))
    return _page_scalars(db, stmt, pp)


@router.post("/reasons", response_model=s.ReasonDef, status_code=201)
def create_reason(body: s.ReasonIn, db: DbSession, _: AdminUser):
    row = Reason(id=uid(), kind=body.kind, label=body.label.strip(), active=True)
    db.add(row)
    _guard_unique(db, f"'{body.label.strip()}' already exists for this kind of reason.")
    return row


@router.put("/reasons/{reason_id}", response_model=s.ReasonDef)
def update_reason(reason_id: str, body: s.ReasonUpdate, db: DbSession, _: AdminUser):
    row = db.get(Reason, reason_id)
    if row is None:
        raise ApiError("Reason not found.", status_code=404)
    if body.label is not None:
        row.label = body.label.strip()
    if body.active is not None:
        row.active = body.active
    _guard_unique(db, "That label already exists for this kind of reason.")
    return row


# --- fee structures (owner only) ----------------------------------------

@router.get("/fee-structures", response_model=Page[s.FeeStructure])
def list_fee_structures(
    db: DbSession, _: AdminUser, pp: PageDep, course_id: str | None = None
):
    stmt = select(FeeStructure).order_by(
        FeeStructure.course_id, FeeStructure.semester_number, FeeStructure.fee_type
    )
    if course_id:
        stmt = stmt.where(FeeStructure.course_id == course_id)
    return _page_scalars(db, stmt, pp)


@router.post("/fee-structures", response_model=s.FeeStructure, status_code=201)
def create_fee_structure(body: s.FeeStructureIn, db: DbSession, _: AdminUser):
    _validate_fee_structure(db, body)
    row = FeeStructure(id=uid(), **body.model_dump())
    db.add(row)
    _guard_unique(db, "A fee for that course, batch, semester and type already exists.")
    return row


@router.put("/fee-structures/{fs_id}", response_model=s.FeeStructure)
def update_fee_structure(fs_id: str, body: s.FeeStructureIn, db: DbSession, _: AdminUser):
    row = db.get(FeeStructure, fs_id)
    if row is None:
        raise ApiError("Fee structure not found.", status_code=404)
    _validate_fee_structure(db, body)
    for k, v in body.model_dump().items():
        setattr(row, k, v)
    _guard_unique(db, "A fee for that course, batch, semester and type already exists.")
    return row


def _validate_fee_structure(db: DbSession, body: s.FeeStructureIn) -> None:
    if db.get(Course, body.course_id) is None:
        raise ApiError("Unknown course.", status_code=404)
    if body.applicable_batch_id:
        batch = db.get(AcademicBatch, body.applicable_batch_id)
        if batch is None:
            raise ApiError("Unknown batch.", status_code=404)
        # An override naming another course's batch would never resolve — the
        # lookup is always keyed by the student's own course.
        if batch.course_id != body.course_id:
            raise ApiError("That batch does not belong to the selected course.")

    fee_type = db.get(FeeTypeDef, body.fee_type)
    if fee_type is None:
        raise ApiError(f"Unknown fee type: {body.fee_type}", status_code=404)
    # Misc dues are raised per student by a bulk assignment, never priced by a
    # structure — a structure row would let it accrue on the ladder.
    if body.fee_type == MISC_CHARGE_FEE_TYPE:
        raise ApiError("Miscellaneous fees are assigned under Misc Assignments, not priced here.")

    # One-time fees are not part of a semester ladder, and a recurring fee has to
    # sit on one — mixing the two would make `resolve_fee_structure` unresolvable.
    if fee_type.is_one_time and body.semester_number is not None:
        raise ApiError(f"'{body.fee_type}' is a one-time fee and cannot carry a semester.")
    if not fee_type.is_one_time and body.semester_number is None:
        raise ApiError(f"'{body.fee_type}' is a per-semester fee and needs a semester.")


@router.post("/fee-structures/bulk", response_model=s.FeeStructureBulkResult)
def bulk_fee_structures(body: s.FeeStructureBulkIn, db: DbSession, _: AdminUser):
    """Upsert a whole course's fee grid in one action — an existing
    (course, batch, semester, type) row gets its amount updated, not a 409."""
    seen: set[tuple] = set()
    for item in body.items:
        _validate_fee_structure(db, item)
        key = (item.course_id, item.applicable_batch_id, item.semester_number, item.fee_type)
        if key in seen:
            raise ApiError("The same course, batch, semester and type appears twice in the request.")
        seen.add(key)
    created, updated = bulk_upsert_fee_structures(db, [i.model_dump() for i in body.items])
    return s.FeeStructureBulkResult(created=created, updated=updated)


@router.post("/fee-structures/apply-college", response_model=s.CollegeFeeApplyResult)
def apply_college_fee(body: s.CollegeFeeApplyIn, db: DbSession, user: AdminUser):
    upserted, charged = apply_fee_college_wide(
        db,
        fee_type=body.fee_type,
        amount=body.amount,
        scope=body.scope,
        semester_number=body.semester_number,
        charge_current_students=body.charge_current_students,
        actor_id=user.id,
    )
    return s.CollegeFeeApplyResult(structures_upserted=upserted, students_charged=charged)


# --- users (owner only) --------------------------------------------------

@router.get("/users", response_model=Page[s.User])
def list_users(db: DbSession, _: AdminUser, pp: PageDep):
    return _page_scalars(db, select(User).order_by(User.name), pp)


@router.post("/users", response_model=s.User, status_code=201)
def create_user(body: s.UserIn, db: DbSession, _: AdminUser):
    row = User(
        id=uid(),
        username=body.username,
        password_hash=hash_password(body.password),
        name=body.name,
        role=body.role,
        active=body.active,
    )
    db.add(row)
    _guard_unique(db, f"The username '{body.username}' is already taken.")
    return row


@router.put("/users/{user_id}", response_model=s.User)
def update_user(user_id: str, body: s.UserUpdate, db: DbSession, admin: AdminUser):
    row = db.get(User, user_id)
    if row is None:
        raise ApiError("User not found.", status_code=404)

    # Locking yourself out, or demoting yourself out of the only admin role, is a
    # one-way door — refuse it rather than make it recoverable only via SQL.
    if row.id == admin.id:
        if body.active is False:
            raise ApiError("You cannot disable your own account.")
        if body.role is not None and body.role != "admin":
            raise ApiError("You cannot remove your own owner access.")

    if body.password:
        row.password_hash = hash_password(body.password)
    if body.name is not None:
        row.name = body.name
    if body.role is not None:
        row.role = body.role
    if body.active is not None:
        row.active = body.active

    db.flush()
    return row
