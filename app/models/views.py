from decimal import Decimal

from sqlalchemy import Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class VFeeStatus(Base):
    """Read-only mapping over the `v_fee_status` SQL view (created in the initial
    Alembic migration). Payment status is derived here and *only* here — it is
    never a column on `ledgers`, so it cannot go stale when a receipt is
    cancelled or a fee is waived.

    Mapped as a normal entity purely so reporting queries can join it; nothing
    ever writes to it.
    """

    __tablename__ = "v_fee_status"
    __table_args__ = {"info": {"is_view": True}}

    ledger_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    student_id: Mapped[str] = mapped_column(String(36))
    amount_due: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    amount_paid: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    balance: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    payment_status: Mapped[str] = mapped_column(String(16))
