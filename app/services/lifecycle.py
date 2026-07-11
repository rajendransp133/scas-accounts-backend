"""The student lifecycle: admit → confirm → promote → graduate, plus the two
exits (cancelled admission, dropout).

Every function here runs inside the request's single transaction, so a failure
part-way through leaves nothing half-applied.
"""

from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import ApiError
from app.core.ids import uid
from app.models import AcademicBatch, FeeLedger, Student, StudentStatusHistory
from app.models.enums import RECONCILE_EXEMPT_STATUSES
from app.services.audit import ledger_label, log_audit, rupee
from app.services.fees import (
    ZERO,
    generate_ledgers_for_semester,
    ledger_state,
    resolve_fee_structure,
    student_balance,
)
from app.services.sequences import next_application_no, next_roll_no

# The six personal-data fields a working office cannot admit a student
# without. `email` is deliberately absent — not every guardian has one.
MANDATORY_DETAILS = (
    "phone",
    "date_of_birth",
    "gender",
    "address",
    "guardian_name",
    "guardian_phone",
)


def _today() -> date:
    return datetime.now(UTC).date()


def _log_status(db: Session, student_id: str, frm: str, to: str, reason: str) -> None:
    db.add(
        StudentStatusHistory(
            id=uid(),
            student_id=student_id,
            from_status=frm,
            to_status=to,
            changed_on=_today(),
            reason=reason,
        )
    )


def get_student(db: Session, student_id: str) -> Student:
    student = db.get(Student, student_id)
    if student is None:
        raise ApiError("Student not found.", status_code=404)
    return student


def admit_student(db: Session, data: dict) -> Student:
    """Admit *provisionally*: an application number and the one-time admission fee.

    No roll number and no semester ladder yet — those are minted by
    `confirm_admission` once the student actually joins, so a no-show never burns
    a roll number or accrues tuition they will never owe.
    """
    batch = db.get(AcademicBatch, data["batch_id"])
    if batch is None:
        raise ApiError("Unknown batch.", status_code=404)

    student = Student(
        id=uid(),
        batch_id=batch.id,
        application_no=next_application_no(db),
        roll_no=None,
        name=data["name"],
        current_semester=1,
        status="provisional",
        admitted_on=data["admitted_on"],
        confirmed_on=None,
        graduated_on=None,
        phone=data.get("phone"),
        email=data.get("email"),
        date_of_birth=data.get("date_of_birth"),
        gender=data.get("gender"),
        address=data.get("address"),
        guardian_name=data.get("guardian_name"),
        guardian_phone=data.get("guardian_phone"),
    )
    db.add(student)
    db.flush()

    fs = resolve_fee_structure(db, batch.course_id, batch.id, None, "admission")
    if fs is not None:
        db.add(
            FeeLedger(
                id=uid(),
                student_id=student.id,
                fee_structure_id=fs.id,
                fee_type="admission",
                semester_number=None,
                amount_due=fs.amount,
                due_date=None,
            )
        )
        db.flush()

    return student


def confirm_admission(db: Session, student_id: str) -> Student:
    """The student joined: go active and accrue the semester-1 fee ladder.

    No roll number is minted here. Roll numbers are assigned later, in a
    batch, by `generate_roll_numbers` — so a class can be rolled in
    alphabetical order rather than in the order admissions happened to be
    confirmed. Until then, every receipt and lookup uses the application
    number (`STUDENT_REF` falls back to it automatically).
    """
    student = get_student(db, student_id)
    if student.status != "provisional":
        raise ApiError("Only a provisional admission can be confirmed.")

    student.status = "active"
    student.confirmed_on = _today()
    _log_status(db, student.id, "provisional", "active", "Admission confirmed — student joined")
    db.flush()

    generate_ledgers_for_semester(db, student, 1)
    return student


def generate_roll_numbers(db: Session, batch_id: str, actor_id: str) -> int:
    """Assign roll numbers to every active, not-yet-rolled student in a batch.

    Minted only on demand — a college wants a class rolled alphabetically,
    not in the order admissions happened to be confirmed. So:

    - The **first** run for a batch (no roll numbers exist in it yet) assigns
      alphabetically by name — the natural order for a freshly admitted class.
    - Every **later** run (the batch already has at least one roll number)
      assigns in admission order (`admitted_on`, then `application_no` to
      break a same-day tie) — new admissions joining an already-rolled class
      take the next numbers in the order they were admitted, not re-sorted by
      name into the middle of the roll.

    Provisional students are untouched: a no-show never consumes a roll
    number, confirmation is still the gate.
    """
    batch = db.get(AcademicBatch, batch_id)
    if batch is None:
        raise ApiError("Unknown batch.", status_code=404)

    has_existing_rolls = db.execute(
        select(Student.id).where(Student.batch_id == batch_id, Student.roll_no.isnot(None))
    ).first() is not None

    order = Student.name if not has_existing_rolls else (Student.admitted_on, Student.application_no)
    order_by = order if isinstance(order, tuple) else (order,)

    pending = db.execute(
        select(Student)
        .where(
            Student.batch_id == batch_id,
            Student.status == "active",
            Student.roll_no.is_(None),
        )
        .order_by(*order_by)
    ).scalars().all()

    for student in pending:
        student.roll_no = next_roll_no(db, batch_id)

    if pending:
        log_audit(
            db,
            action="roll_numbers_generated",
            actor_id=actor_id,
            detail=(
                f"Generated {len(pending)} roll number(s) for batch {batch.batch_name} "
                f"({'alphabetical' if not has_existing_rolls else 'admission order'})"
            ),
            ref=batch_id,
        )
    db.flush()
    return len(pending)


def cancel_admission(db: Session, student_id: str, reason: str, actor_id: str) -> Student:
    """The student never turned up. No roll number was ever assigned, so the batch
    sequence is untouched.

    Any *unpaid* balance is written off by pulling `amount_due` down to what was
    actually collected — otherwise someone who never joined would sit in the
    outstanding-dues reports forever. An admission fee already paid is
    **forfeited**: the receipt stays active and still counts as collection.
    """
    student = get_student(db, student_id)
    if student.status != "provisional":
        raise ApiError("Only a provisional admission can be cancelled.")

    ledgers = db.execute(
        select(FeeLedger).where(FeeLedger.student_id == student_id)
    ).scalars().all()

    for ledger in ledgers:
        state = ledger_state(db, ledger.id)
        if state is None or state.balance <= ZERO:
            continue
        written_off = state.balance
        ledger.amount_due = state.amount_paid  # the write-off *is* the lowered due
        log_audit(
            db,
            action="fee_waived",
            actor_id=actor_id,
            student_id=student_id,
            amount=written_off,
            ref=ledger.id,
            detail=f"Written off {rupee(written_off)} — {ledger_label(ledger)} (admission cancelled)",
        )

    log_audit(
        db,
        action="admission_cancelled",
        actor_id=actor_id,
        student_id=student_id,
        detail=reason,
    )
    _log_status(db, student_id, student.status, "admission_cancelled", reason)
    student.status = "admission_cancelled"
    db.flush()
    return student


def promote_students(db: Session, student_ids: list[str], actor_id: str) -> int:
    """Move active students up one semester and accrue the next semester's ledger.
    Backlog/repeater students are simply not passed in."""
    students = db.execute(
        select(Student).where(Student.id.in_(student_ids))
    ).scalars().all()

    promoted = 0
    for student in students:
        if student.status != "active":
            continue
        current = student.current_semester
        nxt = current + 1
        student.current_semester = nxt
        db.flush()

        generate_ledgers_for_semester(db, student, nxt)
        log_audit(
            db,
            action="promoted",
            actor_id=actor_id,
            student_id=student.id,
            detail=f"Promoted Sem {current} → Sem {nxt}",
            ref=student.batch_id,
        )
        promoted += 1

    return promoted


def graduate_students(db: Session, student_ids: list[str], actor_id: str) -> int:
    """Archive active students at their current semester.

    Ledgers are deliberately untouched: a graduate who left owing money keeps
    appearing in the outstanding-fee reports.
    """
    students = db.execute(
        select(Student).where(Student.id.in_(student_ids))
    ).scalars().all()

    graduated = 0
    for student in students:
        if student.status != "active":
            continue
        _log_status(db, student.id, student.status, "graduated", "Completed the programme")
        log_audit(
            db,
            action="graduated",
            actor_id=actor_id,
            student_id=student.id,
            detail=f"Graduated from Sem {student.current_semester}",
            ref=student.batch_id,
        )
        student.status = "graduated"
        student.graduated_on = _today()
        graduated += 1

    db.flush()
    return graduated


def initiate_dropout(
    db: Session,
    student_id: str,
    reason: str,
    waivers: list[dict],
    actor_id: str,
) -> Student:
    """Status change + history + the operator's per-line decision on outstanding
    fees + the one-time dropout_processing fee, then reconcile.

    Ordering is load-bearing: the waivers are applied **before** the processing
    fee is raised, so the fee can never be caught up in a write-off. It is charged
    on the way out and is not waivable.

    Every waiver is audited — a write-off is money the college chose not to
    collect, and the owner has to be able to see who chose that.
    """
    student = get_student(db, student_id)
    if student.status in ("dropout_initiated", "dropout_cleared", "dropout_pending_dues"):
        raise ApiError("This student is already dropping out.")
    if student.status in ("admission_cancelled", "graduated"):
        raise ApiError(f"A {student.status.replace('_', ' ')} student cannot drop out.")

    batch = db.get(AcademicBatch, student.batch_id)

    _log_status(db, student_id, student.status, "dropout_initiated", reason)
    # Flip the status *before* reconciling — reconcile ignores active students, so
    # leaving it as "active" here would strand the dropout.
    student.status = "dropout_initiated"
    db.flush()

    log_audit(
        db,
        action="dropout_initiated",
        actor_id=actor_id,
        student_id=student_id,
        detail=reason,
    )

    # --- waivers first ---
    for w in waivers:
        if not w.get("waive"):
            continue
        ledger = db.get(FeeLedger, w["ledger_id"])
        # Never write off a line belonging to someone else, or one already settled.
        if ledger is None or ledger.student_id != student_id:
            continue
        state = ledger_state(db, ledger.id)
        if state is None or state.balance <= ZERO:
            continue
        waived: Decimal = state.balance
        ledger.amount_due = state.amount_paid
        log_audit(
            db,
            action="fee_waived",
            actor_id=actor_id,
            student_id=student_id,
            amount=waived,
            ref=ledger.id,
            detail=f"Waived {rupee(waived)} — {ledger_label(ledger)}",
        )
    db.flush()

    # --- then the exit fee, which is therefore never waivable ---
    if batch is not None:
        fs = resolve_fee_structure(db, batch.course_id, batch.id, None, "dropout_processing")
        if fs is not None:
            already = db.execute(
                select(FeeLedger).where(
                    FeeLedger.student_id == student_id,
                    FeeLedger.fee_type == "dropout_processing",
                )
            ).scalar_one_or_none()
            if already is None:
                db.add(
                    FeeLedger(
                        id=uid(),
                        student_id=student_id,
                        fee_structure_id=fs.id,
                        fee_type="dropout_processing",
                        semester_number=None,
                        amount_due=fs.amount,
                        due_date=None,
                    )
                )
                db.flush()

    return reconcile_dropout_status(db, student_id)


def reconcile_dropout_status(db: Session, student_id: str) -> Student:
    """Recompute a dropout's cleared/pending status from live balances.

    Only meaningful once a dropout is under way. The `graduated` guard matters:
    a graduate may still owe money, and payments and receipt cancellations both
    land here — without it, settling a graduate's leftover dues would silently
    reclassify them as a dropout.
    """
    student = get_student(db, student_id)
    if student.status in RECONCILE_EXEMPT_STATUSES:
        return student

    balance = student_balance(db, student_id)
    new_status = "dropout_cleared" if balance <= ZERO else "dropout_pending_dues"

    if new_status != student.status:
        _log_status(
            db,
            student_id,
            student.status,
            new_status,
            "All dues cleared" if balance <= ZERO else "Outstanding dues remain",
        )
        student.status = new_status
        db.flush()

    return student


EDITABLE_DETAILS = (
    "name",
    "phone",
    "email",
    "date_of_birth",
    "gender",
    "address",
    "guardian_name",
    "guardian_phone",
)

DETAIL_LABELS = {
    "name": "Name",
    "phone": "Phone",
    "email": "Email",
    "date_of_birth": "Date of Birth",
    "gender": "Gender",
    "address": "Address",
    "guardian_name": "Guardian",
    "guardian_phone": "Guardian Phone",
}


def update_student_details(
    db: Session, student_id: str, patch: dict, actor_id: str
) -> Student:
    """Only the whitelisted fields are copied out of `patch`, so this can never
    move the student's batch, roll number, semester or status however it is
    called. An unchanged submit writes nothing."""
    student = get_student(db, student_id)

    changed: list[str] = []
    for key in EDITABLE_DETAILS:
        if key not in patch:
            continue
        value = patch[key]
        # These six are mandatory at admission — an edit cannot blank them out
        # again, even though the patch schema allows null for a true optional
        # field like email.
        if value is None and key in MANDATORY_DETAILS:
            raise ApiError(f"{DETAIL_LABELS[key]} cannot be cleared — it is a required field.")
        if value == getattr(student, key):
            continue
        setattr(student, key, value)
        changed.append(key)

    if not changed:
        return student

    log_audit(
        db,
        action="student_updated",
        actor_id=actor_id,
        student_id=student_id,
        detail="Updated " + ", ".join(DETAIL_LABELS[k] for k in changed),
    )
    db.flush()
    return student
