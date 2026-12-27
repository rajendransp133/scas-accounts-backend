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
    # Nullable only for students admitted before these fields existed.
    aadhaar_no: str | None
    ref_teacher_id: str | None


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
    # Nullable here so legacy students (admitted before these fields existed)
    # can be backfilled via the edit form.
    aadhaar_no: str | None = Field(default=None, pattern=r"^\d{12}$")
    ref_teacher_id: str | None = None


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
    aadhaar_no: str = Field(pattern=r"^\d{12}$")
    ref_teacher_id: str


class ReasonRequest(BaseModel):
    reason: str = Field(min_length=1, max_length=500)


class BulkStudentsRequest(BaseModel):
    student_ids: list[str] = Field(min_length=1)


class DuesOverride(BaseModel):
    """The owner's decision to promote one student despite pending fees."""

    student_id: str
    reason_id: str
    note: str | None = Field(default=None, max_length=300)


class AdvanceRequest(BulkStudentsRequest):
    dues_overrides: list[DuesOverride] = []


class BulkResult(BaseModel):
    count: int


class AdvanceResult(BaseModel):
    """The outcome of a merged promote-or-graduate run: some students moved
    up a semester, some graduated, and some — owing money and so ineligible
    for a No Due Certificate — were diverted into a dropout instead."""

    promoted: int
    graduated: int
    dropped_out: int
    # Promoted over unpaid dues by the owner's override — counted apart from
    # `promoted`, which is clean promotions only.
    promoted_with_dues: int = 0


class DropoutWaiver(BaseModel):
    ledger_id: str
    waive: bool


class DropoutRequest(BaseModel):
    reason: str = Field(min_length=1, max_length=500)
    waivers: list[DropoutWaiver] = []


class ReadmitRequest(BaseModel):
    new_batch_id: str
    semester_number: int = Field(ge=1)
    reason_id: str
    note: str | None = Field(default=None, max_length=300)


class TransferRequest(BaseModel):
    target_batch_id: str
    semester_number: int = Field(ge=1)
    reason_id: str
    note: str | None = Field(default=None, max_length=300)


class TransferRow(BaseModel):
    """One fee type in a course transfer: what was paid under the old course,
    what the new course charges, and how the two reconcile."""

    fee_type: str
    label: str
    old_due: Money
    old_paid: Money
    new_fee: Money
    credit: Money  # paid under the old course, applied against new_fee
    balance: Money  # still to pay on the new line
    surplus: Money  # paid under the old course and not usable — to be refunded


class TransferPreview(BaseModel):
    from_semester: int
    to_semester: int
    to_course_name: str
    to_batch_name: str
    rows: list[TransferRow]
    credit_applied: Money
    new_charged: Money
    surplus: Money


class TransferResult(TransferPreview):
    student: "Student"


class LedgerRow(ORMModel):
    """A ledger line with its derived payment state. Status is computed from
    (amount_due − active receipts), never stored."""

    id: str
    student_id: str
    # NULL on a misc-assignment line, which has no fee structure behind it.
    fee_structure_id: str | None
    misc_assignment_id: str | None = None
    fee_type: FeeType
    # The misc purpose ("Library fine") on a misc-assignment line; None otherwise.
    label: str | None = None
    semester_number: int | None
    amount_due: Money
    due_date: date | None
    amount_paid: Money
    balance: Money
    payment_status: LedgerStatus


class MiscReceipt(ORMModel):
    id: str
    student_id: str
    # The type's label as it read at collection time — a snapshot, never
    # rewritten by a later label edit.
    fee_label: str
    misc_fee_type_code: str | None = None
    # The misc due this receipt settles; None for an ad-hoc misc receipt.
    ledger_id: str | None = None
    amount: Money
    concession: Money
    receipt_no: str
    paid_on: datetime
    mode: PaymentMode
    upi_txn_time: datetime | None = None
    upi_payee_name: str | None = None
    upi_txn_id: str | None = None
    status: str
    cancelled_reason: str | None = None
    cancelled_by: str | None = None
    # A pending cancellation request exists for this receipt.
    cancel_requested: bool = False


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
    ref_teacher_name: str | None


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
    ref_teacher_name: str | None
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
    # Ad-hoc misc receipts only — they have no ledger line, so they stay apart
    # from total_paid. Misc receipts that settle a misc due are inside total_paid.
    misc_collected: Money

    status_history: list[StatusHistory]
    audit: list[AuditEntry]


class ReceiptLine(BaseModel):
    id: str
    ledger_id: str
    fee_type: FeeType
    label: str | None = None
    semester_number: int | None
    amount_paid: Money


class GroupedReceipt(BaseModel):
    """One entry per receipt number — the unit the student was handed, and the
    unit that gets cancelled."""

    receipt_no: str
    paid_on: datetime
    mode: PaymentMode
    upi_txn_time: datetime | None = None
    upi_payee_name: str | None = None
    upi_txn_id: str | None = None
    status: str
    cancelled_reason: str | None = None
    # A pending cancellation request exists for this receipt — the tables show
    # the state and accounts staff can't file a second request.
    cancel_requested: bool = False
    student_id: str
    student_name: str
    student_ref: str
    course: str
    batch_name: str
    total: Money
    lines: list[ReceiptLine]


StudentDetail.model_rebuild()
