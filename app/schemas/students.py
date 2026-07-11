from datetime import date, datetime

from pydantic import BaseModel, Field

from app.schemas.common import (
    FeeType,
    Gender,
    LedgerStatus,
    Money,
    ORMModel,
    PaymentMode,
    StudentStatus,
)


class Student(ORMModel):
    id: str
    batch_id: str
    application_no: str
    roll_no: str | None
    name: str
    current_semester: int
    status: StudentStatus
    admitted_on: date
    confirmed_on: date | None
    graduated_on: date | None
    # Mandatory on every student except email — see AdmitRequest.
    phone: str
    email: str | None
    date_of_birth: date
    gender: Gender
    address: str
    guardian_name: str
    guardian_phone: str


class PersonalDetails(BaseModel):
    """The fields the edit form owns. batch, roll number, semester and status are
    deliberately absent — those move only through a workflow, never through a form."""

    name: str | None = Field(default=None, min_length=1, max_length=120)
    phone: str | None = None
    email: str | None = None
    date_of_birth: date | None = None
    gender: Gender | None = None
    address: str | None = None
    guardian_name: str | None = None
    guardian_phone: str | None = None


class AdmitRequest(BaseModel):
    """Personal data on a student is not optional in practice — every field
    here is mandatory except `email`, since not every guardian has one."""

    batch_id: str
    name: str = Field(min_length=1, max_length=120)
    admitted_on: date
    phone: str = Field(min_length=1, max_length=32)
    email: str | None = None
    date_of_birth: date
    gender: Gender
    address: str = Field(min_length=1)
    guardian_name: str = Field(min_length=1, max_length=120)
    guardian_phone: str = Field(min_length=1, max_length=32)


class ReasonRequest(BaseModel):
    reason: str = Field(min_length=1, max_length=500)


class BulkStudentsRequest(BaseModel):
    student_ids: list[str] = Field(min_length=1)


class BulkResult(BaseModel):
    count: int


class DropoutWaiver(BaseModel):
    ledger_id: str
    waive: bool


class DropoutRequest(BaseModel):
    reason: str = Field(min_length=1, max_length=500)
    waivers: list[DropoutWaiver] = []


class LedgerRow(ORMModel):
    """A ledger line with its derived payment state. Status is computed from
    (amount_due − active receipts), never stored."""

    id: str
    student_id: str
    fee_structure_id: str
    fee_type: FeeType
    semester_number: int | None
    amount_due: Money
    due_date: date | None
    amount_paid: Money
    balance: Money
    payment_status: LedgerStatus


class MiscReceipt(ORMModel):
    id: str
    student_id: str
    fee_label: str
    amount: Money
    concession: Money
    receipt_no: str
    paid_on: datetime
    mode: PaymentMode
    status: str
    cancelled_reason: str | None = None
    cancelled_by: str | None = None


class MiscReceiptRow(MiscReceipt):
    """A misc receipt with the student joined on — the list page shows the name,
    and the PDF needs it to print, so create returns this shape too."""

    student_name: str
    student_ref: str


class StatusHistory(ORMModel):
    id: str
    student_id: str
    from_status: str
    to_status: str
    changed_on: date
    reason: str


class AuditEntry(ORMModel):
    id: str
    action: str
    student_id: str | None
    actor_id: str
    at: datetime
    detail: str
    amount: Money | None
    ref: str | None
    actor_name: str | None = None


class StudentListRow(Student):
    """A student row for the list page, carrying the joined context and the
    outstanding balance the page shows per student."""

    student_ref: str
    department: str
    dept_id: str
    course: str
    course_code: str
    course_id: str
    batch_name: str
    balance: Money


class StudentDetail(BaseModel):
    """The /students/[id] hub, in one round trip — the page renders every one of
    these blocks, and fetching them separately would mean six waterfall requests."""

    student: Student
    student_ref: str
    department: str
    course: str
    course_id: str
    dept_id: str
    batch_name: str
    final_semester: int
    # The one-time exit fee, shown in the dropout modal — it is raised *after* the
    # waivers are applied, so it can never be waived.
    dropout_fee: Money

    ledgers: list[LedgerRow]
    total_due: Money
    total_paid: Money
    balance: Money

    receipts: list["GroupedReceipt"]
    misc_receipts: list[MiscReceipt]
    misc_collected: Money  # kept apart from total_paid — a misc receipt has no ledger line

    status_history: list[StatusHistory]
    audit: list[AuditEntry]


class ReceiptLine(BaseModel):
    id: str
    ledger_id: str
    fee_type: FeeType
    semester_number: int | None
    amount_paid: Money


class GroupedReceipt(BaseModel):
    """One entry per receipt number — the unit the student was handed, and the
    unit that gets cancelled."""

    receipt_no: str
    paid_on: datetime
    mode: PaymentMode
    status: str
    cancelled_reason: str | None = None
    student_id: str
    student_name: str
    student_ref: str
    course: str
    batch_name: str
    total: Money
    lines: list[ReceiptLine]


StudentDetail.model_rebuild()
