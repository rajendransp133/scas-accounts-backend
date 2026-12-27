from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.ids import uid
from app.models.enums import (
    MISC_ASSIGNMENT_STATUSES,
    MISC_CHARGE_FEE_TYPE,
    PAYMENT_MODES,
    RECEIPT_STATUSES,
    sql_in,
)

# Money is Numeric, never float — a rupee must never drift.
MONEY = Numeric(12, 2)
ZERO = Decimal("0.00")


class FeeTypeDef(Base):
    """The master list of fee types — a Masters-editable table, not a closed
    code-level enum. `is_one_time` decides whether a fee sits on the semester
    ladder or stands alone (like `admission`, `dropout_processing`).

    `protected` marks the two built-ins the lifecycle workflows hard-code
    (`admission`, `dropout_processing`): their `is_one_time` flag can never be
    flipped, because `services/lifecycle.py` depends on it being true.
    """

    __tablename__ = "fee_types"

    code: Mapped[str] = mapped_column(String(32), primary_key=True)
    label: Mapped[str] = mapped_column(String(60), nullable=False)
    is_one_time: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    protected: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    @property
    def priceable(self) -> bool:
        """Whether a fee structure may price this type. The built-in `misc` type
        is raised per student by a bulk misc assignment and is never priced, so
        the fee grid must not offer it (the structure endpoints refuse it)."""
        return self.code != MISC_CHARGE_FEE_TYPE


class MiscFeeType(Base):
    """The master list of miscellaneous fee purposes (fines, ID reissue, …) —
    a Masters-editable table, open to both roles. Misc receipts pick from it
    instead of typing free text, so misc collections can be reported per type
    exactly like ladder fees. No `protected`/`is_one_time` analog: nothing in
    the workflows hard-codes a misc purpose."""

    __tablename__ = "misc_fee_types"

    code: Mapped[str] = mapped_column(String(32), primary_key=True)
    label: Mapped[str] = mapped_column(String(60), nullable=False)


class FeeStructure(Base):
    """What a fee costs. `applicable_batch_id` NULL is the course-wide default;
    a row naming a batch overrides it for that batch."""

    __tablename__ = "fee_structures"
    __table_args__ = (
        # NULLS NOT DISTINCT: without it Postgres treats every NULL as unique, so
        # the course-wide default (batch NULL) and one-time fees (semester NULL)
        # could be inserted twice over and `resolve_fee_structure` would pick
        # arbitrarily between them.
        UniqueConstraint(
            "course_id",
            "applicable_batch_id",
            "semester_number",
            "fee_type",
            name="uq_fee_structure",
            postgresql_nulls_not_distinct=True,
        ),
        CheckConstraint("amount >= 0", name="ck_fee_structures_amount"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    course_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("courses.id"), nullable=False, index=True
    )
    # Indexed: `resolve_fee_structure` looks overrides up by batch on every
    # fee accrual.
    applicable_batch_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("batches.id"), nullable=True, index=True
    )
    # NULL for one-time fees (admission, dropout_processing): priced once per
    # course. Their *ledger* lines are still charged into the student's
    # current semester.
    semester_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # FK, not a CHECK — the closed set moved to the `fee_types` master table.
    fee_type: Mapped[str] = mapped_column(
        String(32), ForeignKey("fee_types.code"), nullable=False
    )
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)


class MiscFeeAssignment(Base):
    """One bulk "charge this misc fee to these students" action — the header
    row behind a set of `misc`-type ledger lines. Unlike a misc *receipt*, the
    lines it raises are dues: they sit in the student's balance, show as
    pending, and are paid through the ordinary `/payments` flow.

    Cancelling an assignment never deletes anything: each line's unpaid
    remainder is waived (amount_due pulled down to amount_paid), exactly like
    any other waiver."""

    __tablename__ = "misc_fee_assignments"
    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_misc_assignments_amount"),
        CheckConstraint(
            f"status IN ({sql_in(MISC_ASSIGNMENT_STATUSES)})", name="ck_misc_assignments_status"
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    misc_fee_type_code: Mapped[str] = mapped_column(
        String(32), ForeignKey("misc_fee_types.code"), nullable=False, index=True
    )
    # Snapshot of the type's label — a later label edit must not rewrite history.
    fee_label: Mapped[str] = mapped_column(String(120), nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The filter set the students were picked with — kept for the record only;
    # the charged set is the ledger lines themselves.
    filters: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    student_count: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    created_by: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    cancelled_by: Mapped[str | None] = mapped_column(String(36), ForeignKey("users.id"), nullable=True)
    cancelled_reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class FeeLedger(Base):
    """What a student owes. `amount_due` is pulled *down* by a waiver or a
    write-off — that is how a waiver is recorded; there is no credit row.

    A line comes either from a fee structure (the ladder, admission, dropout
    processing) or from a bulk misc assignment — never both, never neither."""

    __tablename__ = "ledgers"
    __table_args__ = (
        # Makes ledger generation idempotent: promoting twice cannot double-charge.
        # `misc_assignment_id` is NULL for every structure-backed line, so they
        # collide exactly as before; misc lines are unique per assignment, so a
        # student can carry two separate fines but never one assignment twice.
        UniqueConstraint(
            "student_id",
            "semester_number",
            "fee_type",
            "misc_assignment_id",
            name="uq_ledger_line",
            postgresql_nulls_not_distinct=True,
        ),
        CheckConstraint(
            "(fee_structure_id IS NULL) <> (misc_assignment_id IS NULL)",
            name="ck_ledgers_source",
        ),
        # The fee-status report filters by semester and fee type across all
        # students — neither is a leading column of uq_ledger_line.
        Index("ix_ledgers_semester_fee_type", "semester_number", "fee_type"),
        CheckConstraint("amount_due >= 0", name="ck_ledgers_amount"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    student_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("students.id"), nullable=False, index=True
    )
    # NULL only for a misc-assignment line (see ck_ledgers_source).
    fee_structure_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("fee_structures.id"), nullable=True
    )
    misc_assignment_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("misc_fee_assignments.id"), nullable=True, index=True
    )
    # FK, not a CHECK — denormalised for display, but validated against the
    # `fee_types` master table rather than a closed code-level set.
    fee_type: Mapped[str] = mapped_column(
        String(32), ForeignKey("fee_types.code"), nullable=False
    )
    # Every line — admission, dropout processing and misc assignments included —
    # is stamped with the semester it was charged in. Nullable only for legacy safety.
    semester_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    amount_due: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)


class FeeReceipt(Base):
    """One row per fee line. A receipt covering several lines writes several rows
    sharing one `receipt_no` and `paid_on`; they are cancelled together as a unit."""

    __tablename__ = "receipts"
    __table_args__ = (
        CheckConstraint(f"mode IN ({sql_in(PAYMENT_MODES)})", name="ck_receipts_mode"),
        CheckConstraint(f"status IN ({sql_in(RECEIPT_STATUSES)})", name="ck_receipts_status"),
        CheckConstraint("amount_paid > 0", name="ck_receipts_amount"),
        # Lookup for the duplicate-reference guard. Not unique: the lines of one
        # receipt legitimately share a reference.
        Index(
            "ix_receipts_upi_txn_id", "upi_txn_id",
            postgresql_where=text("upi_txn_id IS NOT NULL"),
        ),
        # Lookup for the duplicate-reference guard. Not unique: the lines of one
        # receipt legitimately share a reference.
        Index(
            "ix_receipts_upi_txn_id", "upi_txn_id",
            postgresql_where=text("upi_txn_id IS NOT NULL"),
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    ledger_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("ledgers.id"), nullable=False, index=True
    )
    receipt_no: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    amount_paid: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    # Stamped server-side at save. Bills are always "now" — never backdated.
    paid_on: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    mode: Mapped[str] = mapped_column(String(16), nullable=False)
    # Mandatory when mode == "upi" (enforced in services/payments.py, not here —
    # a cash receipt legitimately has neither). Same value on every line of one
    # receipt, exactly like mode and paid_on.
    upi_txn_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    upi_payee_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    # The bank's transaction reference (UTR). Required when mode == "upi"; unique among
    # active fee AND misc receipts (services/payments.py::_guard_duplicate_upi_txn).
    upi_txn_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # The bank's transaction reference (UTR). Required when mode == "upi"; unique across
    # fee AND misc receipts among active ones (services/payments.py::_guard_duplicate_upi_txn).
    upi_txn_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Soft-cancel only. Nothing is ever hard-deleted.
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active", index=True)
    cancelled_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    cancelled_by: Mapped[str | None] = mapped_column(String(36), ForeignKey("users.id"), nullable=True)


class MiscReceipt(Base):
    """A misc collection. Two kinds:

    - ad-hoc (`ledger_id` NULL): fines, ID reissue — no ledger line, so it is
      deliberately excluded from a student's Due/Paid/Balance, which would
      otherwise show Paid > Due. These get their own "collected" total.
    - settling a misc due (`ledger_id` set): pays a bulk-assigned misc ledger
      line, and `v_fee_status` counts it as a payment on that line. Misc dues
      are collected only this way, never through a fee receipt."""

    __tablename__ = "misc_receipts"
    __table_args__ = (
        CheckConstraint(f"mode IN ({sql_in(PAYMENT_MODES)})", name="ck_misc_receipts_mode"),
        CheckConstraint(f"status IN ({sql_in(RECEIPT_STATUSES)})", name="ck_misc_receipts_status"),
        CheckConstraint("amount > 0", name="ck_misc_receipts_amount"),
        # One row per misc receipt, so the DB can enforce it. A cancelled receipt
        # releases its reference.
        Index(
            "uq_misc_receipts_upi_txn_id", "upi_txn_id", unique=True,
            postgresql_where=text("upi_txn_id IS NOT NULL AND status = 'active'"),
        ),
        # One row per misc receipt, so the DB can enforce it. A cancelled receipt
        # releases its reference.
        Index(
            "uq_misc_receipts_upi_txn_id", "upi_txn_id", unique=True,
            postgresql_where=text("upi_txn_id IS NOT NULL AND status = 'active'"),
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    student_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("students.id"), nullable=False, index=True
    )
    # The display snapshot of the type's label at collection time — a later
    # label edit must not rewrite printed history (same philosophy as the
    # denormalised ledger fee_type and write-time-rendered audit detail).
    fee_label: Mapped[str] = mapped_column(String(120), nullable=False)
    # Nullable only for belt-and-braces on legacy rows — the migration backfills
    # every existing label into the master, and new receipts always carry one.
    misc_fee_type_code: Mapped[str | None] = mapped_column(
        String(32), ForeignKey("misc_fee_types.code"), nullable=True, index=True
    )
    # The misc-assignment ledger line this receipt settles; NULL when ad-hoc.
    ledger_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("ledgers.id"), nullable=True, index=True
    )
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    # The concession *already netted out* of `amount` — stored so the printed
    # receipt and the audit trail can show what was waived. On a receipt that
    # settles a misc due the concession has also lowered that line's amount_due.
    concession: Mapped[Decimal] = mapped_column(MONEY, nullable=False, default=ZERO)
    receipt_no: Mapped[str] = mapped_column(String(32), unique=True, nullable=False, index=True)
    paid_on: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    mode: Mapped[str] = mapped_column(String(16), nullable=False)
    # Mandatory when mode == "upi" (enforced in services/payments.py, not here).
    upi_txn_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    upi_payee_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    # The bank's transaction reference (UTR). Required when mode == "upi"; unique among
    # active fee AND misc receipts (services/payments.py::_guard_duplicate_upi_txn).
    upi_txn_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # The bank's transaction reference (UTR). Required when mode == "upi"; unique across
    # fee AND misc receipts among active ones (services/payments.py::_guard_duplicate_upi_txn).
    upi_txn_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active", index=True)
    cancelled_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    cancelled_by: Mapped[str | None] = mapped_column(String(36), ForeignKey("users.id"), nullable=True)
