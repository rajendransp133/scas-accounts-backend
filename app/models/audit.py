from datetime import datetime
from decimal import Decimal

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.ids import uid
from app.models.enums import AUDIT_ACTIONS, sql_in


class AuditLog(Base):
    """Append-only: who decided what — including the money-moving decisions
    (waivers, cancellations) that never touch a student's status."""

    __tablename__ = "audit_log"
    __table_args__ = (
        CheckConstraint(f"action IN ({sql_in(AUDIT_ACTIONS)})", name="ck_audit_action"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    action: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    student_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("students.id"), nullable=True, index=True
    )
    actor_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), nullable=False, index=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    # Rendered at write time on purpose: the log must still read the same after
    # the fee labels or amounts underneath it are edited.
    detail: Mapped[str] = mapped_column(Text, nullable=False)
    amount: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    ref: Mapped[str | None] = mapped_column(String(64), nullable=True)  # receipt_no / ledger_id / batch_id
