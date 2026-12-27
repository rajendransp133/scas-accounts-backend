from datetime import date, datetime

from pydantic import BaseModel

from app.schemas.common import FeeType, LedgerStatus, Money, PaymentMode


class FeeStatusColumn(BaseModel):
    """One fee type's due/paid/balance/status within a pivoted report row."""

    amount_due: Money
    amount_paid: Money
    balance: Money
    payment_status: LedgerStatus
    ledger_id: str


class FeeTypeColumnMeta(BaseModel):
    """A fee-type column header — only fee types present in the filtered
    result are included, so the column set can vary with the filters."""

    code: FeeType
    label: str


class MiscTypeColumnMeta(BaseModel):
    """A misc-type column header for the expanded Misc Collected group. `code`
    is the misc fee type code, or the fee_label of a legacy untyped receipt."""

    code: str
    label: str


class FeeStatusPivotRow(BaseModel):
    """One row per (student, semester), joined student → batch → course → dept.
    Fee types are a column dimension (`fee_types`, keyed by fee type code) — a
    student's ledger lines for a semester collapse into one row instead of one
    row per fee type. One-time fees (`admission`, `dropout_processing`) are
    charged into the student's semester at the time, so they share that
    semester's row. Mirrors the
    frontend's `FeeStatusPivotRow` in `lib/types.ts`."""

    student_id: str
    student_ref: str  # roll no once confirmed, else the application no
    student_name: str
    student_status: str
    phone: str
    guardian_phone: str
    department: str
    course: str
    batch_name: str
    semester_number: int | None
    dept_id: str
    course_id: str
    batch_id: str
    fee_types: dict[str, FeeStatusColumn]
    total_due: Money
    total_paid: Money
    total_balance: Money
    total_status: LedgerStatus
    # Misc receipts (no ledger line — never folded into total_paid, invariant
    # #10; repeated on every semester row) plus what was paid against
    # bulk-assigned misc dues on this row's semester (those ARE ledger lines,
    # so they are also inside total_paid).
    misc_collected: Money
    # misc_collected split by MiscTypeColumnMeta.code.
    misc_types: dict[str, Money]
    # Ledger total_paid plus misc receipts — the all-in figure for the row.
    # Assigned-misc payments are already in total_paid, so not added twice.
    total_collected: Money


class DepartmentSummary(BaseModel):
    department: str
    due: Money
    collected: Money
    outstanding: Money


class FeeSummary(BaseModel):
    totalDue: Money
    totalCollected: Money
    totalOutstanding: Money
    # The same outstanding with students in dropout statuses excluded — an
    # extra cut, not a replacement (invariant #7 keeps dropouts in reports).
    totalOutstandingExclDropouts: Money
    # Misc receipts + paid bulk-assigned misc dues.
    totalMiscCollected: Money
    # totalCollected + misc receipts (assigned-misc payments are already in
    # totalCollected).
    totalOverallCollected: Money
    byDepartment: list[DepartmentSummary]
    byPaymentStatus: dict[str, int]


class FeeStatusReport(BaseModel):
    """Paginated **by student**: a page holds `page_size` students' pivot rows
    (a student contributes one row per semester), while `summary` and
    `fee_type_columns` always cover the FULL filtered set — a report total that
    shrank to the visible page would misstate the college's outstanding."""

    rows: list[FeeStatusPivotRow]
    fee_type_columns: list[FeeTypeColumnMeta]
    misc_type_columns: list[MiscTypeColumnMeta]
    summary: FeeSummary
    total: int  # distinct matching students across all pages
    page: int
    page_size: int


class TeacherReferralRow(BaseModel):
    """One teacher with their referred students rolled up — who brought
    students in, how many of them dropped out, how many still owe money."""

    teacher_id: str
    teacher_name: str
    teacher_phone: str
    dept_name: str
    referred: int  # students matching the filters
    active: int
    dropped_out: int  # status in the dropout leg
    unpaid_students: int  # per-student balance > 0
    total_due: Money
    total_paid: Money
    total_balance: Money


class TeacherReferralSummary(BaseModel):
    teachers: int
    referred: int
    dropped_out: int
    unpaid_students: int
    total_due: Money
    total_paid: Money
    total_balance: Money


class TeacherReferralReport(BaseModel):
    """`rows` is one page of teachers; `summary` always covers the FULL
    filtered set — same invariant as the fee-status report."""

    rows: list[TeacherReferralRow]
    summary: TeacherReferralSummary
    total: int  # matching teachers across all pages
    page: int
    page_size: int


class TeacherReferralStudentRow(BaseModel):
    """One referred student under a teacher's drill-down, with the same
    per-student totals the rollup counted."""

    student_id: str
    student_ref: str
    student_name: str
    status: str
    course: str
    batch_name: str
    current_semester: int
    total_due: Money
    total_paid: Money
    balance: Money
    payment_status: LedgerStatus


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
    upi_txn_time: datetime | None
    upi_payee_name: str | None
    upi_txn_id: str | None
    # A pending cancellation request exists for this receipt.
    cancel_requested: bool = False


class CollectionsReport(BaseModel):
    """`rows` is one page; the money totals always cover the FULL filtered set.
    `total` is (and was) the Money sum — the row count lives in `total_rows`."""

    rows: list[CollectionRow]
    total: Money
    cash_total: Money
    upi_total: Money
    total_rows: int
    page: int
    page_size: int


class CollectionsHeadline(BaseModel):
    """Today / this month / this year over the UNFILTERED books (UTC dates)."""

    today_total: Money
    today_cash: Money
    today_upi: Money
    month_total: Money
    year_total: Money


class CollectionsBucket(BaseModel):
    """One group of the filtered day-book — key, display label and sort string
    are all server-computed so the page just renders."""

    key: str
    label: str
    sort: str
    receipts: int  # distinct receipt numbers in the bucket
    cash: Money
    upi: Money
    total: Money


class CollectionsPeriodTotal(BaseModel):
    total: Money
    cash: Money
    upi: Money
    fee: Money  # ladder fee receipts
    misc: Money  # misc receipts
    receipts: int  # distinct receipt numbers


class CollectionsDayRow(BaseModel):
    date: date
    total: Money
    cash: Money
    upi: Money
    receipts: int


class CollectionsTypeRow(BaseModel):
    """One fee type or misc type's takings today and over the week so far."""

    kind: str  # "fee" | "misc"
    label: str
    today: Money
    week: Money
    receipts: int  # distinct receipts this week carrying this type


class CollectionsToday(BaseModel):
    """Today's and this week's collections only — what accounts staff see in
    place of the owner's Collections summary. `week_start` is the Monday (UTC);
    `by_day` runs Monday → today, zero-filled."""

    today: CollectionsPeriodTotal
    week: CollectionsPeriodTotal
    by_day: list[CollectionsDayRow]
    by_type: list[CollectionsTypeRow]
    today_date: date
    week_start: date


class CollectionsSummary(BaseModel):
    headline: CollectionsHeadline
    buckets: list[CollectionsBucket]
    # Misc collections per defined misc fee type (same date/mode filters as
    # `buckets`) — the "subdivision" view misc receipts get now that their
    # purpose comes from a master table.
    by_misc_type: list[CollectionsBucket]


class PendingFeeLine(BaseModel):
    ledger_id: str
    fee_type: FeeType
    # The misc purpose on a misc-assignment line; None for structure-backed lines.
    label: str | None = None
    misc_assignment_id: str | None = None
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
    # Everything owed, fee lines and misc dues together.
    total_outstanding: Money
    # Open fee lines — what a fee receipt (/payments) can settle.
    lines: list[PendingFeeLine]
    # Open bulk-assigned misc dues — settled only through a misc receipt.
    misc_lines: list[PendingFeeLine]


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
