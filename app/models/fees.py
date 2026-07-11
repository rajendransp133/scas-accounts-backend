from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.ids import uid
from app.models.enums import PAYMENT_MODES, RECEIPT_STATUSES, sql_in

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
    applicable_batch_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("batches.id"), nullable=True
    )
    # NULL for one-time fees (admission, dropout_processing).
    semester_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # FK, not a CHECK — the closed set moved to the `fee_types` master table.
    fee_type: Mapped[str] = mapped_column(
        String(32), ForeignKey("fee_types.code"), nullable=False
    )
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)


class FeeLedger(Base):
    """What a student owes. `amount_due` is pulled *down* by a waiver or a
    write-off — that is how a waiver is recorded; there is no credit row."""

    __tablename__ = "ledgers"
    __table_args__ = (
        # Makes ledger generation idempotent: promoting twice cannot double-charge.
        UniqueConstraint(
            "student_id",
            "semester_number",
            "fee_type",
            name="uq_ledger_line",
            postgresql_nulls_not_distinct=True,
        ),
        CheckConstraint("amount_due >= 0", name="ck_ledgers_amount"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    student_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("students.id"), nullable=False, index=True
    )
    fee_structure_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("fee_structures.id"), nullable=False
    )
    # FK, not a CHECK — denormalised for display, but validated against the
    # `fee_types` master table rather than a closed code-level set.
    fee_type: Mapped[str] = mapped_column(
        String(32), ForeignKey("fee_types.code"), nullable=False
    )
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
    # Soft-cancel only. Nothing is ever hard-deleted.
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active", index=True)
    cancelled_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    cancelled_by: Mapped[str | None] = mapped_column(String(36), ForeignKey("users.id"), nullable=True)


class MiscReceipt(Base):
    """Ad-hoc charges (fines, ID reissue) with no ledger line — deliberately
    excluded from a student's Due/Paid/Balance, which would otherwise show
    Paid > Due. They get their own "collected" total."""

    __tablename__ = "misc_receipts"
    __table_args__ = (
        CheckConstraint(f"mode IN ({sql_in(PAYMENT_MODES)})", name="ck_misc_receipts_mode"),
        CheckConstraint(f"status IN ({sql_in(RECEIPT_STATUSES)})", name="ck_misc_receipts_status"),
        CheckConstraint("amount > 0", name="ck_misc_receipts_amount"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    student_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("students.id"), nullable=False, index=True
    )
    fee_label: Mapped[str] = mapped_column(String(120), nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    # The concession *already netted out* of `amount` — stored only so the
    # printed receipt and the audit trail can show what was waived. A misc
    # receipt has no ledger line, so there is no amount_due to pull down.
    concession: Mapped[Decimal] = mapped_column(MONEY, nullable=False, default=ZERO)
    receipt_no: Mapped[str] = mapped_column(String(32), unique=True, nullable=False, index=True)
    paid_on: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    mode: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active", index=True)
    cancelled_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    cancelled_by: Mapped[str | None] = mapped_column(String(36), ForeignKey("users.id"), nullable=True)
