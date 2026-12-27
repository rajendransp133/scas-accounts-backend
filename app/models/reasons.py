from sqlalchemy import Boolean, CheckConstraint, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.ids import uid
from app.models.enums import REASON_KINDS, sql_in


class Reason(Base):
    """An owner-defined entry in a dropdown of "why" — one table for every kind of
    decision that needs a justification (`REASON_KINDS`). Rows are deactivated, never
    deleted, and the audit log stores the label as it read at the time, so a rename
    cannot rewrite history."""

    __tablename__ = "reasons"
    __table_args__ = (
        CheckConstraint(f"kind IN ({sql_in(REASON_KINDS)})", name="ck_reasons_kind"),
        UniqueConstraint("kind", "label", name="uq_reasons_kind_label"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    kind: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    label: Mapped[str] = mapped_column(String(120), nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
