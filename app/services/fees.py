"""Fee resolution and ledger generation.

Paid/partial/unpaid is never stored — it is read from the `v_fee_status` view,
which recomputes it from (amount_due − sum of ACTIVE receipts) on every read. So
cancelling a receipt or waiving a fee cannot leave a stale status behind.
"""

from decimal import Decimal

from sqlalchemy import Row, literal_column, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core.errors import ApiError
from app.core.ids import uid
from app.models import AcademicBatch, Course, FeeLedger, FeeStructure, FeeTypeDef, Student
from app.models.views import VFeeStatus
from app.services.audit import fee_type_label, log_audit, rupee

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


def reprice_semester_for_readmit(
    db: Session, student: Student, semester: int, actor_id: str
) -> None:
    """Charge a returning student their target semester at the new batch's prices.

    `generate_ledgers_for_semester` skips any fee type that already has a line, but
    a student who left mid-semester has lines for it that the dropout waived down
    to what they'd paid — so skipping would readmit them into that semester free.
    Instead an existing line is raised back to the current price (never lowered,
    never below what's already been paid, so prior payments count as credit) and a
    missing one is created.
    """
    batch = db.get(AcademicBatch, student.batch_id)
    if batch is None:
        return
    db.flush()  # ledger_state reads the view; autoflush is off

    existing = {
        ledger.fee_type: ledger
        for ledger in db.execute(
            select(FeeLedger).where(
                FeeLedger.student_id == student.id, FeeLedger.semester_number == semester
            )
        ).scalars()
    }
    for f in fee_lines_for_semester(db, batch.course_id, batch.id, semester):
        if f.fee_type == "dropout_processing":
            continue
        ledger = existing.get(f.fee_type)
        if ledger is None:
            db.add(
                FeeLedger(
                    id=uid(),
                    student_id=student.id,
                    fee_structure_id=f.id,
                    fee_type=f.fee_type,
                    semester_number=semester,
                    amount_due=f.amount,
                    due_date=None,
                )
            )
            continue
        state = ledger_state(db, ledger.id)
        paid = state.amount_paid if state else ZERO
        target = max(f.amount, paid)
        if target > ledger.amount_due:
            restored = target - ledger.amount_due
            ledger.amount_due = target
            log_audit(
                db,
                action="readmitted",
                actor_id=actor_id,
                student_id=student.id,
                amount=restored,
                ref=ledger.id,
                detail=f"Fee restored on return: {rupee(restored)} — {fee_type_label(f.fee_type)}, Sem {semester}",
            )
    db.flush()


def bulk_upsert_fee_structures(db: Session, items: list[dict]) -> tuple[int, int]:
    """Insert-or-update fee structure rows in one statement.

    The conflict target is `uq_fee_structure`, whose NULLS NOT DISTINCT makes
    course-wide defaults (batch NULL) and one-time fees (semester NULL) collide
    properly — an existing row's `amount` is updated instead of raising a 409.
    Postgres `xmax = 0` distinguishes a fresh insert from an updated row.
    """
    stmt = pg_insert(FeeStructure).values([{"id": uid(), **item} for item in items])
    stmt = stmt.on_conflict_do_update(
        constraint="uq_fee_structure",
        set_={"amount": stmt.excluded.amount},
    ).returning(literal_column("(xmax = 0)"))
    freshly_inserted = db.execute(stmt).scalars().all()
    created = sum(1 for is_new in freshly_inserted if is_new)
    return created, len(freshly_inserted) - created


def apply_fee_college_wide(
    db: Session,
    *,
    fee_type: str,
    amount: Decimal,
    scope: str,
    semester_number: int | None,
    charge_current_students: bool,
    actor_id: str,
) -> tuple[int, int]:
    """Set one per-semester fee as the course-wide default across every course.

    Scopes: `semester` = one semester number in every course long enough to
    have it; `all_semesters` = each course's full ladder; `current_semesters` =
    exactly the (course, semester) pairs active students sit in today.

    When `charge_current_students` is set, every active student whose current
    semester was targeted gets their ledger topped up via
    `generate_ledgers_for_semester` — which materialises *all* missing lines of
    the defined structure for that semester (idempotent), not only this fee.
    """
    ftype = db.get(FeeTypeDef, fee_type)
    if ftype is None:
        raise ApiError(f"Unknown fee type: {fee_type}", status_code=404)
    if ftype.is_one_time:
        raise ApiError(f"'{fee_type}' is a one-time fee — college-wide assignment is per-semester only.")
    if scope == "semester" and semester_number is None:
        raise ApiError("Pick the semester to apply the fee to.")

    courses = db.execute(select(Course)).scalars().all()
    targets: set[tuple[str, int]] = set()
    if scope == "semester":  # semester_number checked above
        targets = {(c.id, semester_number) for c in courses if semester_number <= final_semester(c)}
    elif scope == "all_semesters":
        targets = {(c.id, sem) for c in courses for sem in range(1, final_semester(c) + 1)}
    else:  # current_semesters
        last_sem = {c.id: final_semester(c) for c in courses}
        pairs = db.execute(
            select(AcademicBatch.course_id, Student.current_semester)
            .join(AcademicBatch, Student.batch_id == AcademicBatch.id)
            .where(Student.status == "active")
            .distinct()
        ).all()
        targets = {(cid, sem) for cid, sem in pairs if sem <= last_sem.get(cid, 0)}

    if not targets:
        raise ApiError("Nothing to apply — no course or semester matches that scope.")

    items = [
        {
            "course_id": course_id,
            "applicable_batch_id": None,
            "semester_number": sem,
            "fee_type": fee_type,
            "amount": amount,
        }
        for course_id, sem in sorted(targets)
    ]
    created, updated = bulk_upsert_fee_structures(db, items)

    charged = 0
    if charge_current_students:
        rows = db.execute(
            select(Student, AcademicBatch.course_id)
            .join(AcademicBatch, Student.batch_id == AcademicBatch.id)
            .where(Student.status == "active")
        ).all()
        for student, course_id in rows:
            if (course_id, student.current_semester) in targets:
                if generate_ledgers_for_semester(db, student, student.current_semester):
                    charged += 1

    scope_text = {
        "semester": f"Sem {semester_number}, every course",
        "all_semesters": "every semester of every course",
        "current_semesters": "each active student's current semester",
    }[scope]
    log_audit(
        db,
        action="college_fee_applied",
        actor_id=actor_id,
        detail=(
            f"College-wide {fee_type_label(fee_type)} fee of {rupee(amount)} applied to "
            f"{scope_text}: {created + updated} fee lines set, {charged} students charged."
        ),
        amount=amount,
    )
    return created + updated, charged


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
