from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.ids import uid
from app.models.enums import CANCELLATION_KINDS, CANCELLATION_STATUSES, sql_in


class CancellationRequest(Base):
    """An accounts-staff request to cancel a receipt, awaiting the owner's
    decision. Admins cancel directly (their cancel auto-approves any pending
    request); accounts staff go through here. The request row itself is the
    approval record — `decided_by`/`decided_at` say who ruled and when.

    `receipt_no` identifies the target for both kinds: the group number for a
    fee receipt (every line sharing it is voided together) and the unique
    receipt number for a misc receipt.
    """

    __tablename__ = "cancellation_requests"
    __table_args__ = (
        CheckConstraint(
            f"kind IN ({sql_in(CANCELLATION_KINDS)})", name="ck_cancellation_kind"
        ),
        CheckConstraint(
            f"status IN ({sql_in(CANCELLATION_STATUSES)})",
            name="ck_cancellation_status",
        ),
        # The DB backstop for the friendly duplicate guard in the service: one
        # PENDING request per receipt, ever — decided ones stay as history.
        Index(
            "uq_cancellation_pending",
            "kind",
            "receipt_no",
            unique=True,
            postgresql_where=text("status = 'pending'"),
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    receipt_no: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    requested_by: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=False
    )
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    decided_by: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=True
    )
    decided_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    decline_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
