"""Fee resolution and ledger generation.

Paid/partial/unpaid is never stored — it is read from the `v_fee_status` view,
which recomputes it from (amount_due − sum of ACTIVE receipts) on every read. So
cancelling a receipt or waiving a fee cannot leave a stale status behind.
"""

from decimal import Decimal

from sqlalchemy import Row, select
from sqlalchemy.orm import Session

from app.core.ids import uid
from app.models import AcademicBatch, Course, FeeLedger, FeeStructure, Student
from app.models.views import VFeeStatus

ZERO = Decimal("0.00")


def final_semester(course: Course) -> int:
    """The last semester of a programme — the one a student graduates *from*."""
    return course.duration_years * 2


def resolve_fee_structure(
    db: Session,
    course_id: str,
    batch_id: str,
    semester: int | None,
    fee_type: str,
) -> FeeStructure | None:
    """A batch-specific override beats the course-wide default (batch NULL).

    `semester` is None for one-time fees; SQLAlchemy renders `== None` as IS NULL,
    which is exactly the match we want there.
    """
    override = db.execute(
        select(FeeStructure).where(
            FeeStructure.course_id == course_id,
            FeeStructure.applicable_batch_id == batch_id,
            FeeStructure.semester_number == semester,
            FeeStructure.fee_type == fee_type,
        )
    ).scalar_one_or_none()
    if override is not None:
        return override

    return db.execute(
        select(FeeStructure).where(
            FeeStructure.course_id == course_id,
            FeeStructure.applicable_batch_id.is_(None),
            FeeStructure.semester_number == semester,
            FeeStructure.fee_type == fee_type,
        )
    ).scalar_one_or_none()


def fee_lines_for_semester(
    db: Session, course_id: str, batch_id: str, semester: int
) -> list[FeeStructure]:
    """Every fee type applicable to a course/batch/semester, deduped by fee type
    with the batch override winning over the course default."""
    rows = db.execute(
        select(FeeStructure).where(
            FeeStructure.course_id == course_id,
            FeeStructure.semester_number == semester,
            (FeeStructure.applicable_batch_id.is_(None))
            | (FeeStructure.applicable_batch_id == batch_id),
        )
    ).scalars().all()

    by_type: dict[str, FeeStructure] = {}
    for f in rows:
        existing = by_type.get(f.fee_type)
        if existing is None or f.applicable_batch_id == batch_id:
            by_type[f.fee_type] = f
    return list(by_type.values())


def generate_ledgers_for_semester(db: Session, student: Student, semester: int) -> list[FeeLedger]:
    """Accrue a student's fee lines for one semester. Skips fee types already
    laddered for that semester, so promoting twice cannot double-charge.

    `dropout_processing` is excluded: it is a one-time exit fee raised by the
    dropout workflow, never part of a semester ladder.
    """
    batch = db.get(AcademicBatch, student.batch_id)
    if batch is None:
        return []

    lines = [
        f
        for f in fee_lines_for_semester(db, batch.course_id, batch.id, semester)
        if f.fee_type != "dropout_processing"
    ]

    existing = set(
        db.execute(
            select(FeeLedger.fee_type).where(
                FeeLedger.student_id == student.id,
                FeeLedger.semester_number == semester,
            )
        ).scalars().all()
    )

    created: list[FeeLedger] = []
    for f in lines:
        if f.fee_type in existing:
            continue
        ledger = FeeLedger(
            id=uid(),
            student_id=student.id,
            fee_structure_id=f.id,
            fee_type=f.fee_type,
            semester_number=semester,
            amount_due=f.amount,
            due_date=None,
        )
        db.add(ledger)
        created.append(ledger)

    db.flush()
    return created


def ledger_state(db: Session, ledger_id: str) -> Row | None:
    """The live derived state of one ledger line, straight from the view.

    Deliberately selects columns rather than the mapped entity: an entity read
    would go through the session's identity map and could hand back a balance
    from before a waiver or payment applied earlier in this same transaction.
    Columns always hit the database.

    Callers must `flush()` any pending ledger/receipt writes first — the session
    is autoflush=False, so unflushed changes are invisible to the view.
    """
    return db.execute(
        select(
            VFeeStatus.amount_due,
            VFeeStatus.amount_paid,
            VFeeStatus.balance,
            VFeeStatus.payment_status,
        ).where(VFeeStatus.ledger_id == ledger_id)
    ).one_or_none()


def student_balance(db: Session, student_id: str) -> Decimal:
    """Everything this student still owes across every ledger line."""
    total = db.execute(
        select(VFeeStatus.balance).where(VFeeStatus.student_id == student_id)
    ).scalars().all()
    return sum(total, ZERO)
