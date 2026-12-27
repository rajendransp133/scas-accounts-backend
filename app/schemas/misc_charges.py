"""Bulk misc fee assignment: pick students by filter, charge each a misc due."""

from datetime import date, datetime

from pydantic import BaseModel, Field

from app.schemas.common import LedgerStatus, Money, StudentStatus


class StudentTargetFilters(BaseModel):
    """The union of the student filters the other pages offer — students list,
    fee-status report, teacher referrals — as one body. Every list is an OR
    within the field and an AND across fields; an empty list means "any".

    `admission_cancelled` students are never targeted whatever `status` says
    (enforced in the query, not here)."""

    search: str | None = Field(default=None, max_length=120)
    dept_id: list[str] = []
    course_id: list[str] = []
    batch_id: list[str] = []
    current_semester: list[int] = []
    status: list[StudentStatus] = ["active"]
    ref_teacher_id: str | None = None
    # Overall unpaid / partial / paid across the student's ledger — the same
    # rule the teacher-referral report applies to per-student totals.
    payment_status: LedgerStatus | None = None


class TargetStudentRow(BaseModel):
    student_id: str
    student_name: str
    student_ref: str
    department: str
    course: str
    batch_name: str
    current_semester: int
    status: StudentStatus
    outstanding: Money


class MiscAssignmentIn(BaseModel):
    misc_fee_type_code: str = Field(min_length=1, max_length=32)
    amount: Money = Field(gt=0)
    due_date: date | None = None
    note: str | None = Field(default=None, max_length=500)
    filters: StudentTargetFilters
    # The preview's unticked rows. The server re-resolves the filters itself,
    # so the charged set is never a client-sent list of who to charge.
    exclude_student_ids: list[str] = []


class MiscAssignmentResult(BaseModel):
    id: str
    student_count: int
    total_amount: Money


class MiscAssignmentRow(BaseModel):
    id: str
    misc_fee_type_code: str
    fee_label: str
    amount: Money
    due_date: date | None
    note: str | None
    filters: dict
    student_count: int
    status: str
    created_by_name: str
    created_at: datetime
    cancelled_reason: str | None
    # Live, from v_fee_status over the assignment's lines.
    total_due: Money
    total_collected: Money
    outstanding: Money
    paid_count: int


class MiscAssignmentStudentRow(BaseModel):
    ledger_id: str
    student_id: str
    student_name: str
    student_ref: str
    phone: str
    guardian_phone: str
    course: str
    batch_name: str
    student_status: StudentStatus
    amount_due: Money
    amount_paid: Money
    balance: Money
    payment_status: LedgerStatus
