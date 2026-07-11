from sqlalchemy import Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class Counter(Base):
    """Backs every generated number (application, roll, receipt). One row per
    sequence scope, taken under a row lock — see `services/sequences.py`."""

    __tablename__ = "counters"

    scope: Mapped[str] = mapped_column(String(80), primary_key=True)
    value: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
