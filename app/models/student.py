from datetime import date

from sqlalchemy import CheckConstraint, Date, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.ids import uid
from app.models.enums import GENDERS, STUDENT_STATUSES, sql_in


class Student(Base):
    __tablename__ = "students"
    __table_args__ = (
        CheckConstraint(f"status IN ({sql_in(STUDENT_STATUSES)})", name="ck_students_status"),
        CheckConstraint(f"gender IN ({sql_in(GENDERS)})", name="ck_students_gender"),
        CheckConstraint("current_semester > 0", name="ck_students_semester"),
        # A cancelled admission releases its Aadhaar so the same person can be
        # re-admitted; anyone else holding the number blocks (service pre-check
        # in lifecycle gives the friendly message, this index catches races).
        Index(
            "uq_students_aadhaar",
            "aadhaar_no",
            unique=True,
            postgresql_where=text("status <> 'admission_cancelled'"),
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    batch_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("batches.id"), nullable=False, index=True
    )
    # Minted for every admission, confirmed or not.
    application_no: Mapped[str] = mapped_column(String(32), unique=True, nullable=False, index=True)
    # NULL until the admission is confirmed — a no-show never consumes a roll number.
    roll_no: Mapped[str | None] = mapped_column(String(32), unique=True, nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    # Stored, and moved only by promotion — never computed from dates.
    current_semester: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)

    admitted_on: Mapped[date] = mapped_column(Date, nullable=False)
    confirmed_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    graduated_on: Mapped[date | None] = mapped_column(Date, nullable=True)

    # Personal data on a student is not optional in practice — only email is
    # left nullable, since not every guardian has one.
    phone: Mapped[str] = mapped_column(String(32), nullable=False)
    email: Mapped[str | None] = mapped_column(String(160), nullable=True)
    date_of_birth: Mapped[date] = mapped_column(Date, nullable=False)
    gender: Mapped[str] = mapped_column(String(16), nullable=False)
    address: Mapped[str] = mapped_column(Text, nullable=False)
    guardian_name: Mapped[str] = mapped_column(String(120), nullable=False)
    guardian_phone: Mapped[str] = mapped_column(String(32), nullable=False)

    # Nullable only for students admitted before these fields existed — new
    # admissions require both (see AdmitRequest).
    aadhaar_no: Mapped[str | None] = mapped_column(String(12), nullable=True)
    ref_teacher_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("teachers.id"), nullable=True, index=True
    )


class StudentStatusHistory(Base):
    """What state changed. The audit log records who decided it."""

    __tablename__ = "status_history"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    student_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("students.id"), nullable=False, index=True
    )
    from_status: Mapped[str] = mapped_column(String(32), nullable=False)
    to_status: Mapped[str] = mapped_column(String(32), nullable=False)
    changed_on: Mapped[date] = mapped_column(Date, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
