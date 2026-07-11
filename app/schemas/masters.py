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
