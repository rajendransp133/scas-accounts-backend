"""Moving an active student from one course to another.

The fee question is what makes this more than a batch swap. The ledger has no
credit rows (invariant 2) and receipts are never moved, so the reconciliation is:

- staying in the same semester, a fee type both courses charge keeps its ledger
  line (`uq_ledger_line` allows one per student/semester/type) and its receipts:
  the line is re-pointed at the new course's fee structure and repriced, so what
  was paid simply counts toward the new price;
- moving to a different semester, the new line is created fresh and the old
  payment is credited by lowering its `amount_due` (the concession mechanic);
- whatever the old course was still owed that the new one doesn't charge is
  waived (the dropout mechanic: `amount_due` pulled down to `amount_paid`);
- paid money the new course has no use for (a fee type it doesn't charge, or one
  that costs less) is the `surplus`: recorded on `student_transfers` and audited,
  for a manual refund. Either way Paid can never exceed Due.

One-time lines (admission, misc) and earlier semesters' dues are left exactly as
they are — they are what the student already owes or has settled.
"""

from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import ApiError
from app.core.ids import uid
from app.models import (
    AcademicBatch,
    Course,
    FeeLedger,
    FeeTypeDef,
    Student,
    StudentTransfer,
)
from app.services.audit import fee_type_label, ledger_label, log_audit, rupee
from app.services.fees import ZERO, fee_lines_for_semester, final_semester, ledger_state
from app.services.lifecycle import _log_status, get_student
from app.services.reasons import reason_text, require_reason


def _plan(db: Session, student: Student, target_batch_id: str, semester: int) -> dict:
    """Validate the move and work out the fee reconciliation, writing nothing."""
    if student.status != "active":
        raise ApiError("Only an active student can be transferred.")

    old_batch = db.get(AcademicBatch, student.batch_id)
    new_batch = db.get(AcademicBatch, target_batch_id)
    if new_batch is None:
        raise ApiError("Unknown batch.", status_code=404)
    if old_batch is None or new_batch.course_id == old_batch.course_id:
        raise ApiError("Choose a batch of a different course — use re-admission to change batch.")
    new_course = db.get(Course, new_batch.course_id)
    if new_course is None or not (1 <= semester <= final_semester(new_course)):
        raise ApiError(f"Semester must be between 1 and {final_semester(new_course)} for this course.")

    one_time = set(
        db.execute(select(FeeTypeDef.code).where(FeeTypeDef.is_one_time.is_(True))).scalars()
    )
    labels = dict(db.execute(select(FeeTypeDef.code, FeeTypeDef.label)).all())

    if semester != student.current_semester:
        clash = db.execute(
            select(FeeLedger.id).where(
                FeeLedger.student_id == student.id, FeeLedger.semester_number == semester
            ).limit(1)
        ).first()
        if clash is not None:
            raise ApiError(f"This student already has fee lines in Sem {semester}.")

    # The old course's recurring lines for the semester the student is in.
    old_lines = db.execute(
        select(FeeLedger).where(
            FeeLedger.student_id == student.id,
            FeeLedger.semester_number == student.current_semester,
            FeeLedger.fee_type.not_in(one_time or {""}),
        )
    ).scalars().all()
    old_paid: dict[str, Decimal] = {}
    old_due: dict[str, Decimal] = {}
    for line in old_lines:
        state = ledger_state(db, line.id)
        paid = state.amount_paid if state else ZERO
        old_paid[line.fee_type] = old_paid.get(line.fee_type, ZERO) + paid
        old_due[line.fee_type] = old_due.get(line.fee_type, ZERO) + line.amount_due

    new_fees = {
        f.fee_type: f
        for f in fee_lines_for_semester(db, new_course.id, new_batch.id, semester)
        if f.fee_type not in one_time
    }

    rows = []
    for ft in sorted(set(old_paid) | set(new_fees)):
        paid = old_paid.get(ft, ZERO)
        fee = new_fees[ft].amount if ft in new_fees else ZERO
        credit = min(paid, fee)
        rows.append(
            {
                "fee_type": ft,
                "label": labels.get(ft) or fee_type_label(ft),
                "old_due": old_due.get(ft, ZERO),
                "old_paid": paid,
                "new_fee": fee,
                "credit": credit,
                "balance": fee - credit,
                "surplus": paid - credit,
            }
        )

    return {
        "old_batch": old_batch,
        "new_batch": new_batch,
        "old_lines": old_lines,
        "new_fees": new_fees,
        "rows": rows,
        "credit_applied": sum((r["credit"] for r in rows), ZERO),
        "new_charged": sum((r["balance"] for r in rows), ZERO),
        "surplus": sum((r["surplus"] for r in rows), ZERO),
        "semester": semester,
        "from_semester": student.current_semester,
        "to_course": new_course,
    }


def _summary(plan: dict) -> dict:
    return {
        "from_semester": plan["from_semester"],
        "to_semester": plan["semester"],
        "to_course_name": plan["to_course"].name,
        "to_batch_name": plan["new_batch"].batch_name,
        "rows": plan["rows"],
        "credit_applied": plan["credit_applied"],
        "new_charged": plan["new_charged"],
        "surplus": plan["surplus"],
    }


def preview_transfer(db: Session, student_id: str, target_batch_id: str, semester: int) -> dict:
    return _summary(_plan(db, get_student(db, student_id), target_batch_id, semester))


def transfer_student(
    db: Session,
    student_id: str,
    target_batch_id: str,
    semester: int,
    reason_id: str,
    note: str | None,
    actor_id: str,
) -> dict:
    student = get_student(db, student_id)
    plan = _plan(db, student, target_batch_id, semester)
    reason = reason_text(require_reason(db, reason_id, "transfer"), note)
    old_batch, new_batch = plan["old_batch"], plan["new_batch"]
    from_semester = student.current_semester

    same_semester = semester == from_semester
    new_fees = plan["new_fees"]

    # 1. Waive what the old course was still owed for this semester — except lines
    # that are about to be repriced in place for the new course.
    for line in plan["old_lines"]:
        if same_semester and line.fee_type in new_fees:
            continue
        state = ledger_state(db, line.id)
        if state is None or state.balance <= ZERO:
            continue
        waived: Decimal = state.balance
        line.amount_due = state.amount_paid
        log_audit(
            db,
            action="fee_waived",
            actor_id=actor_id,
            student_id=student.id,
            amount=waived,
            ref=line.id,
            detail=f"Waived {rupee(waived)} on course transfer — {ledger_label(line)}",
        )
    db.flush()

    # 2. Move the student.
    _log_status(
        db,
        student.id,
        student.status,
        student.status,
        f"Transferred {old_batch.batch_name} → {new_batch.batch_name}: {reason}",
    )
    student.batch_id = new_batch.id
    student.current_semester = semester
    student.roll_no = None  # belongs to the batch they left; minted afresh per batch
    db.flush()

    # 3. The new course's ladder, written directly — `generate_ledgers_for_semester`
    # would skip any fee type the old course already has a line for in this semester.
    by_type = {r["fee_type"]: r for r in plan["rows"]}
    old_by_type = {l.fee_type: l for l in plan["old_lines"]}
    for ft, fs in new_fees.items():
        credit = by_type[ft]["credit"]
        existing = old_by_type.get(ft) if same_semester else None
        if existing is not None:
            paid = by_type[ft]["old_paid"]
            existing.fee_structure_id = fs.id
            existing.amount_due = max(fs.amount, paid)  # surplus stays paid, never Paid > Due
            if credit > ZERO:
                log_audit(
                    db,
                    action="transfer_credit",
                    actor_id=actor_id,
                    student_id=student.id,
                    amount=credit,
                    ref=existing.id,
                    detail=f"Counted {rupee(credit)} paid under the old course — {ledger_label(existing)}",
                )
            continue
        line = FeeLedger(
            id=uid(),
            student_id=student.id,
            fee_structure_id=fs.id,
            fee_type=ft,
            semester_number=semester,
            amount_due=fs.amount - credit,
            due_date=None,
        )
        db.add(line)
        if credit > ZERO:
            log_audit(
                db,
                action="transfer_credit",
                actor_id=actor_id,
                student_id=student.id,
                amount=credit,
                ref=line.id,
                detail=f"Credited {rupee(credit)} paid under the old course — {ledger_label(line)}",
            )
    db.flush()

    # 4. The record, with the surplus a human has to refund.
    transfer = StudentTransfer(
        id=uid(),
        student_id=student.id,
        from_batch_id=old_batch.id,
        to_batch_id=new_batch.id,
        from_semester=from_semester,
        to_semester=semester,
        reason_id=reason_id,
        note=(note or "").strip() or None,
        credit_applied=plan["credit_applied"],
        new_charged=plan["new_charged"],
        surplus=plan["surplus"],
        created_by=actor_id,
        created_at=datetime.now(UTC),
    )
    db.add(transfer)
    surplus_note = (
        f"; {rupee(plan['surplus'])} paid under the old course is to be refunded"
        if plan["surplus"] > ZERO
        else ""
    )
    log_audit(
        db,
        action="course_transferred",
        actor_id=actor_id,
        student_id=student.id,
        amount=plan["surplus"] if plan["surplus"] > ZERO else None,
        detail=(
            f"Transferred {old_batch.batch_name} Sem {from_semester} → "
            f"{plan['to_course'].name} {new_batch.batch_name} Sem {semester} — {reason}{surplus_note}"
        ),
        ref=new_batch.id,
    )
    db.flush()
    return {"student": student, **_summary(plan)}
