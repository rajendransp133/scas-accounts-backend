from datetime import datetime

from pydantic import BaseModel

from app.schemas.common import FeeType, LedgerStatus, Money, PaymentMode


class FeeStatusRow(BaseModel):
    """One row per student ledger line, joined student → batch → course → dept.
    Mirrors `FeeStatusRow` in the frontend's lib/fees.ts."""

    student_id: str
    student_ref: str  # roll no once confirmed, else the application no
    student_name: str
    student_status: str
    department: str
    course: str
    batch_name: str
    semester_number: int | None
    fee_type: FeeType
    amount_due: Money
    amount_paid: Money
    balance: Money
    payment_status: LedgerStatus
    ledger_id: str
    dept_id: str
    course_id: str
    batch_id: str


class DepartmentSummary(BaseModel):
    department: str
    due: Money
    collected: Money
    outstanding: Money


class FeeSummary(BaseModel):
    totalDue: Money
    totalCollected: Money
    totalOutstanding: Money
    byDepartment: list[DepartmentSummary]
    byPaymentStatus: dict[str, int]


class FeeStatusReport(BaseModel):
    rows: list[FeeStatusRow]
    summary: FeeSummary


class CollectionRow(BaseModel):
    """One collected line — a fee receipt row or a misc receipt row. Drives the
    /collections day-book."""

    id: str
    receipt_no: str
    kind: str  # "fee" | "misc"
    paid_on: datetime
    student_id: str
    student_name: str
    student_ref: str
    course: str
    batch_id: str
    batch_name: str
    batch_start_year: int
    semester_number: int | None
    particulars: str
    amount: Money
    mode: PaymentMode


class CollectionsReport(BaseModel):
    rows: list[CollectionRow]
    total: Money
    cash_total: Money
    upi_total: Money


class PendingFeeLine(BaseModel):
    ledger_id: str
    fee_type: FeeType
    semester_number: int | None
    amount_due: Money
    amount_paid: Money
    balance: Money
    payment_status: LedgerStatus


class PendingFees(BaseModel):
    student_id: str
    student_name: str
    student_ref: str
    course: str
    batch_name: str
    total_outstanding: Money
    lines: list[PendingFeeLine]


class FeePreviewLine(BaseModel):
    fee_type: FeeType
    semester_number: int | None
    amount: Money


class FeePreview(BaseModel):
    """What the admissions form shows: the admission fee is due now, the sem-1
    ladder only accrues once the admission is confirmed."""

    due_now: list[FeePreviewLine]
    on_confirmation: list[FeePreviewLine]
    due_now_total: Money
    on_confirmation_total: Money
