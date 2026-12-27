from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.common import CourseLevel, FeeType, Money, ORMModel, Role


class DepartmentIn(BaseModel):
    code: str = Field(min_length=1, max_length=16)
    name: str = Field(min_length=1, max_length=120)


class Department(ORMModel):
    id: str
    code: str
    name: str


class CourseIn(BaseModel):
    dept_id: str
    code: str = Field(min_length=1, max_length=16)
    name: str = Field(min_length=1, max_length=120)
    level: CourseLevel
    duration_years: int = Field(gt=0, le=10)


class Course(ORMModel):
    id: str
    dept_id: str
    code: str
    name: str
    level: CourseLevel
    duration_years: int


class BatchIn(BaseModel):
    """Only the start year is typed in — `end_year` and `batch_name` are
    derived server-side from the course's `duration_years`, so they can never
    drift out of sync with the programme length."""

    course_id: str
    start_year: int = Field(ge=1900, le=2200)


class AcademicBatch(ORMModel):
    id: str
    course_id: str
    batch_name: str
    start_year: int
    end_year: int
    # Server-computed on the list endpoint so the Academic Structure page never
    # has to download the whole student table just to show per-batch counts.
    student_count: int = 0


class TeacherIn(BaseModel):
    dept_id: str
    name: str = Field(min_length=1, max_length=120)
    phone: str = Field(min_length=1, max_length=32)


class Teacher(ORMModel):
    id: str
    dept_id: str
    name: str
    phone: str
    dept_name: str  # joined for display — every list and select shows it


class FeeTypeIn(BaseModel):
    code: str = Field(min_length=1, max_length=32, pattern=r"^[a-z][a-z0-9_]*$")
    label: str = Field(min_length=1, max_length=60)
    is_one_time: bool = False


class FeeTypeUpdate(BaseModel):
    label: str = Field(min_length=1, max_length=60)
    is_one_time: bool


class FeeTypeDef(ORMModel):
    code: str
    label: str
    is_one_time: bool
    protected: bool
    # False for the built-in `misc` type: it is assigned per student under
    # Misc Assignments and can never carry a fee structure.
    priceable: bool


class MiscFeeTypeIn(BaseModel):
    code: str = Field(min_length=1, max_length=32, pattern=r"^[a-z][a-z0-9_]*$")
    label: str = Field(min_length=1, max_length=60)


class MiscFeeTypeUpdate(BaseModel):
    label: str = Field(min_length=1, max_length=60)


class MiscFeeTypeDef(ORMModel):
    code: str
    label: str


ReasonKind = Literal["promotion_override", "transfer", "readmit"]


class ReasonIn(BaseModel):
    kind: ReasonKind
    label: str = Field(min_length=1, max_length=120)


class ReasonUpdate(BaseModel):
    label: str | None = Field(default=None, min_length=1, max_length=120)
    active: bool | None = None


class ReasonDef(ORMModel):
    id: str
    kind: ReasonKind
    label: str
    active: bool


class FeeStructureIn(BaseModel):
    course_id: str
    applicable_batch_id: str | None = None  # None = the course-wide default
    semester_number: int | None = None  # None for one-time fees
    fee_type: FeeType
    amount: Money = Field(ge=0)


class FeeStructure(ORMModel):
    id: str
    course_id: str
    applicable_batch_id: str | None
    semester_number: int | None
    fee_type: FeeType
    amount: Money


class FeeStructureBulkIn(BaseModel):
    items: list[FeeStructureIn] = Field(min_length=1)


class FeeStructureBulkResult(BaseModel):
    created: int
    updated: int


class CollegeFeeApplyIn(BaseModel):
    """Assign one per-semester fee across every course in one action.

    `semester` targets one semester number in every course long enough to have
    it; `all_semesters` covers each course's full ladder; `current_semesters`
    targets exactly the (course, semester) pairs active students sit in today.
    """

    fee_type: FeeType
    amount: Money = Field(ge=0)
    scope: Literal["semester", "all_semesters", "current_semesters"]
    semester_number: int | None = Field(default=None, gt=0)  # required for scope "semester"
    charge_current_students: bool = True


class CollegeFeeApplyResult(BaseModel):
    structures_upserted: int
    students_charged: int


class UserIn(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=4, max_length=128)  # write-only, never returned
    name: str = Field(min_length=1, max_length=120)
    role: Role
    active: bool = True


class UserUpdate(BaseModel):
    """Password is optional on update — omit it to leave the existing hash alone."""

    password: str | None = Field(default=None, min_length=4, max_length=128)
    name: str | None = Field(default=None, min_length=1, max_length=120)
    role: Role | None = None
    active: bool | None = None


class User(ORMModel):
    id: str
    username: str
    name: str
    role: Role
    active: bool
