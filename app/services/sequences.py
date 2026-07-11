"""Every generated number in the system.

The sandbox generated these client-side as `max(existing) + 1`, which hands two
concurrent cashiers the same receipt number. Here each sequence is a row in
`counters`, taken with `SELECT ... FOR UPDATE`: the row lock serialises
concurrent minting, and because it runs inside the caller's transaction, an
admission that later rolls back does not burn a number.

The UNIQUE constraints on students.application_no / students.roll_no /
misc_receipts.receipt_no are the backstop if this is ever bypassed.
"""

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import ApiError
from app.models import AcademicBatch, Course, Counter


def next_value(db: Session, scope: str) -> int:
    row = db.execute(
        select(Counter).where(Counter.scope == scope).with_for_update()
    ).scalar_one_or_none()

    if row is None:
        row = Counter(scope=scope, value=1)
        db.add(row)
        db.flush()
        return 1

    row.value += 1
    db.flush()
    return row.value


def _year() -> int:
    return datetime.now(UTC).year


def next_application_no(db: Session) -> str:
    year = _year()
    return f"APP-{year}-{next_value(db, f'app:{year}'):04d}"


def next_fee_receipt_no(db: Session) -> str:
    year = _year()
    return f"RC-{year}-{next_value(db, f'receipt:{year}'):04d}"


def next_misc_receipt_no(db: Session) -> str:
    year = _year()
    return f"MR-{year}-{next_value(db, f'misc:{year}'):04d}"


def next_roll_no(db: Session, batch_id: str) -> str:
    """`{course.code}-{batch.start_year}-NNN`, sequenced per batch. Minted only at
    confirmation, so a provisional student or a no-show never consumes one."""
    batch = db.get(AcademicBatch, batch_id)
    if batch is None:
        raise ApiError(f"Unknown batch: {batch_id}", status_code=404)
    course = db.get(Course, batch.course_id)
    if course is None:
        raise ApiError(f"Unknown course for batch: {batch_id}", status_code=404)

    seq = next_value(db, f"roll:{batch_id}")
    return f"{course.code}-{batch.start_year}-{seq:03d}"
