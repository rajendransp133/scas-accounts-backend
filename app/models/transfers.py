from datetime import datetime
from decimal import Decimal

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.ids import uid
from app.models.fees import MONEY


class StudentTransfer(Base):
    """One course transfer. The ledger has no credit rows, so any amount the
    student paid under the old course beyond what the new course charges
    (`surplus`) would otherwise be invisible — it is recorded here for a manual refund."""

    __tablename__ = "student_transfers"
    __table_args__ = (
        CheckConstraint("credit_applied >= 0 AND new_charged >= 0 AND surplus >= 0", name="ck_transfers_amounts"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    student_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("students.id"), nullable=False, index=True
    )
    from_batch_id: Mapped[str] = mapped_column(String(36), ForeignKey("batches.id"), nullable=False)
    to_batch_id: Mapped[str] = mapped_column(String(36), ForeignKey("batches.id"), nullable=False)
    from_semester: Mapped[int] = mapped_column(Integer, nullable=False)
    to_semester: Mapped[int] = mapped_column(Integer, nullable=False)
    reason_id: Mapped[str] = mapped_column(String(36), ForeignKey("reasons.id"), nullable=False)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    credit_applied: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    new_charged: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    surplus: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    created_by: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
