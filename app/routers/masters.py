"""Reference data. Departments / courses / batches are open to both roles;
fee structures and users are owner-only."""

from fastapi import APIRouter
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.deps import AdminUser, CurrentUser, DbSession
from app.core.errors import ApiError
from app.core.ids import uid
from app.core.security import hash_password
from app.models import AcademicBatch, Course, Department, FeeStructure, FeeTypeDef, User
from app.schemas import masters as s
from app.schemas.students import BulkResult
from app.services.lifecycle import generate_roll_numbers

router = APIRouter(tags=["masters"])


def _guard_unique(db: DbSession, message: str) -> None:
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise ApiError(message, status_code=409) from exc


# --- departments ---------------------------------------------------------

@router.get("/departments", response_model=list[s.Department])
def list_departments(db: DbSession, _: CurrentUser):
    return db.execute(select(Department).order_by(Department.name)).scalars().all()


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


# --- courses -------------------------------------------------------------

@router.get("/courses", response_model=list[s.Course])
def list_courses(db: DbSession, _: CurrentUser, dept_id: str | None = None):
    stmt = select(Course).order_by(Course.name)
    if dept_id:
        stmt = stmt.where(Course.dept_id == dept_id)
    return db.execute(stmt).scalars().all()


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

@router.get("/batches", response_model=list[s.AcademicBatch])
def list_batches(db: DbSession, _: CurrentUser, course_id: str | None = None):
    stmt = select(AcademicBatch).order_by(AcademicBatch.start_year.desc())
    if course_id:
        stmt = stmt.where(AcademicBatch.course_id == course_id)
    return db.execute(stmt).scalars().all()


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
    return row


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
    return row


@router.post("/batches/{batch_id}/generate-roll-numbers", response_model=BulkResult)
def generate_batch_roll_numbers(batch_id: str, db: DbSession, user: CurrentUser):
    """Alphabetical the first time a batch is rolled; admission order (by
    `admitted_on`) on every run after that, so new joiners take the next
    numbers rather than being re-sorted into the middle of an already-rolled
    class."""
    return BulkResult(count=generate_roll_numbers(db, batch_id, user.id))


# --- fee types (list open to both roles; only the owner edits them) -----

@router.get("/fee-types", response_model=list[s.FeeTypeDef])
def list_fee_types(db: DbSession, _: CurrentUser):
    return db.execute(select(FeeTypeDef).order_by(FeeTypeDef.label)).scalars().all()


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


# --- fee structures (owner only) ----------------------------------------

@router.get("/fee-structures", response_model=list[s.FeeStructure])
def list_fee_structures(db: DbSession, _: AdminUser, course_id: str | None = None):
    stmt = select(FeeStructure).order_by(
        FeeStructure.course_id, FeeStructure.semester_number, FeeStructure.fee_type
    )
    if course_id:
        stmt = stmt.where(FeeStructure.course_id == course_id)
    return db.execute(stmt).scalars().all()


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
    if body.applicable_batch_id and db.get(AcademicBatch, body.applicable_batch_id) is None:
        raise ApiError("Unknown batch.", status_code=404)

    fee_type = db.get(FeeTypeDef, body.fee_type)
    if fee_type is None:
        raise ApiError(f"Unknown fee type: {body.fee_type}", status_code=404)

    # One-time fees are not part of a semester ladder, and a recurring fee has to
    # sit on one — mixing the two would make `resolve_fee_structure` unresolvable.
    if fee_type.is_one_time and body.semester_number is not None:
        raise ApiError(f"'{body.fee_type}' is a one-time fee and cannot carry a semester.")
    if not fee_type.is_one_time and body.semester_number is None:
        raise ApiError(f"'{body.fee_type}' is a per-semester fee and needs a semester.")


# --- users (owner only) --------------------------------------------------

@router.get("/users", response_model=list[s.User])
def list_users(db: DbSession, _: AdminUser):
    return db.execute(select(User).order_by(User.name)).scalars().all()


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
