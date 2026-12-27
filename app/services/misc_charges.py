"""Bulk misc fee assignment.

A misc fee charged to a set of students is a *due*, not a receipt: each
student gets a `misc` ledger line pointing at one `misc_fee_assignments` header.
Being a ledger line is the whole design — its balance and unpaid/partial/paid
status come from `v_fee_status`, it counts in the student's balance (and so in
the `advance_students` dues gate), and it is paid, concession-ed and cancelled
through the ordinary `/payments` flow. Nothing here derives a status.
"""

from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import Select, case, func, insert, select, update
from sqlalchemy.orm import Session

from app.core.errors import ApiError
from app.core.ids import uid
from app.models import (
    AcademicBatch,
    Course,
    Department,
    FeeLedger,
    MiscFeeAssignment,
    MiscFeeType,
    Student,
    User,
)
from app.models.enums import MISC_CHARGE_FEE_TYPE, RECONCILE_EXEMPT_STATUSES
from app.models.views import VFeeStatus
from app.schemas.common import PageParams, page_of
from app.schemas.misc_charges import StudentTargetFilters
from app.services.audit import log_audit, rupee
from app.services.fees import ZERO
from app.services.lifecycle import reconcile_dropout_status
from app.services.queries import STUDENT_REF, _count


# --------------------------------------------------------------------------
# Targeting
# --------------------------------------------------------------------------

def _target_students(f: StudentTargetFilters) -> Select:
    """One row per student matching the filters, with their live outstanding
    balance. Shared by the preview and the assignment itself, so what the owner
    previewed is exactly what gets charged (less the unticked rows)."""
    totals = (
        select(
            VFeeStatus.student_id.label("student_id"),
            func.sum(VFeeStatus.amount_due).label("due"),
            func.sum(VFeeStatus.amount_paid).label("paid"),
            func.sum(VFeeStatus.balance).label("balance"),
        )
        .group_by(VFeeStatus.student_id)
        .subquery("student_totals")
    )
    stmt = (
        select(
            Student.id.label("student_id"),
            Student.name.label("student_name"),
            STUDENT_REF.label("student_ref"),
            Department.name.label("department"),
            Course.name.label("course"),
            AcademicBatch.batch_name.label("batch_name"),
            Student.current_semester.label("current_semester"),
            Student.status.label("status"),
            func.coalesce(totals.c.balance, ZERO).label("outstanding"),
        )
        .join(AcademicBatch, Student.batch_id == AcademicBatch.id)
        .join(Course, AcademicBatch.course_id == Course.id)
        .join(Department, Course.dept_id == Department.id)
        .outerjoin(totals, totals.c.student_id == Student.id)
        # A cancelled admission never joined — it is never charged.
        .where(Student.status != "admission_cancelled")
    )

    if f.search and f.search.strip():
        like = f"%{f.search.strip()}%"
        stmt = stmt.where(
            Student.name.ilike(like)
            | Student.roll_no.ilike(like)
            | Student.application_no.ilike(like)
        )
    if f.dept_id:
        stmt = stmt.where(Department.id.in_(f.dept_id))
    if f.course_id:
        stmt = stmt.where(Course.id.in_(f.course_id))
    if f.batch_id:
        stmt = stmt.where(AcademicBatch.id.in_(f.batch_id))
    if f.current_semester:
        stmt = stmt.where(Student.current_semester.in_(f.current_semester))
    if f.status:
        stmt = stmt.where(Student.status.in_(f.status))
    if f.ref_teacher_id:
        stmt = stmt.where(Student.ref_teacher_id == f.ref_teacher_id)
    if f.payment_status:
        # Same unpaid/partial/paid rule as `_referral_students_subq`, on totals.
        paid = func.coalesce(totals.c.paid, ZERO)
        derived = case(
            (paid <= 0, "unpaid"),
            (paid < func.coalesce(totals.c.due, ZERO), "partial"),
            else_="paid",
        )
        stmt = stmt.where(derived == f.payment_status)

    return stmt.order_by(Student.name, Student.id)


def preview_targets(db: Session, f: StudentTargetFilters, pp: PageParams) -> dict:
    stmt = _target_students(f)
    total = _count(db, stmt)
    rows = db.execute(stmt.offset(pp.offset).limit(pp.page_size)).mappings().all()
    return page_of([dict(r) for r in rows], total, pp)


# --------------------------------------------------------------------------
# Workflows
# --------------------------------------------------------------------------

def assign_misc_fee(
    db: Session,
    *,
    misc_fee_type_code: str,
    amount: Decimal,
    due_date,
    note: str | None,
    filters: StudentTargetFilters,
    exclude_student_ids: list[str],
    actor_id: str,
) -> tuple[MiscFeeAssignment, int]:
    """Charge one misc fee to every student the filters select, less the
    excluded ones — one `misc` ledger line each, all under one header row.

    The set is resolved here from the filters, never taken from the client as
    a list of who to charge; the client can only *remove* students from it."""
    mtype = db.get(MiscFeeType, misc_fee_type_code)
    if mtype is None:
        raise ApiError(f"Unknown misc fee type: {misc_fee_type_code}", status_code=404)
    if amount <= ZERO:
        raise ApiError("Amount must be greater than zero.")

    targets = _target_students(filters).subquery("targets")
    ids_q = select(targets.c.student_id, targets.c.current_semester)
    if exclude_student_ids:
        ids_q = ids_q.where(targets.c.student_id.not_in(exclude_student_ids))
    semester_of = dict(db.execute(ids_q).tuples().all())
    student_ids = list(semester_of)
    if not student_ids:
        raise ApiError("No students match — nothing to assign.")

    assignment = MiscFeeAssignment(
        id=uid(),
        misc_fee_type_code=mtype.code,
        fee_label=mtype.label,
        amount=amount,
        due_date=due_date,
        note=note.strip() if note and note.strip() else None,
        filters=filters.model_dump(mode="json"),
        student_count=len(student_ids),
        status="active",
        created_by=actor_id,
        created_at=datetime.now(UTC),
    )
    db.add(assignment)
    db.flush()

    # One statement, however many students — each line lands on that
    # student's current semester.
    db.execute(
        insert(FeeLedger),
        [
            {
                "id": uid(),
                "student_id": sid,
                "fee_structure_id": None,
                "misc_assignment_id": assignment.id,
                "fee_type": MISC_CHARGE_FEE_TYPE,
                "semester_number": semester_of[sid],
                "amount_due": amount,
                "due_date": due_date,
            }
            for sid in student_ids
        ],
    )

    log_audit(
        db,
        action="misc_fee_assigned",
        actor_id=actor_id,
        amount=amount,
        ref=assignment.id,
        detail=(
            f"{mtype.label} of {rupee(amount)} assigned to {len(student_ids)} "
            f"student{'s' if len(student_ids) != 1 else ''} "
            f"({rupee(amount * len(student_ids))} in all)."
        ),
    )
    db.flush()
    return assignment, len(student_ids)


def cancel_misc_assignment(db: Session, assignment_id: str, reason: str, actor_id: str) -> None:
    """Withdraw an assignment. Nothing is deleted: each line's *unpaid*
    remainder is waived (amount_due pulled down to amount_paid — invariant 2),
    and every waiver is audited. Money already collected stays collected; the
    receipts are not touched (cancel those separately if it was refunded)."""
    assignment = db.get(MiscFeeAssignment, assignment_id)
    if assignment is None:
        raise ApiError("Misc assignment not found.", status_code=404)
    if assignment.status == "cancelled":
        raise ApiError("This assignment is already cancelled.", status_code=409)

    # Columns, not entities — see `services/fees.py::ledger_state`. The caller's
    # transaction may already hold these rows in the identity map.
    lines = db.execute(
        select(
            FeeLedger.id,
            FeeLedger.student_id,
            VFeeStatus.amount_paid,
            VFeeStatus.balance,
        )
        .join(VFeeStatus, VFeeStatus.ledger_id == FeeLedger.id)
        .where(FeeLedger.misc_assignment_id == assignment_id)
    ).all()

    waived_total = ZERO
    touched: set[str] = set()
    updates = []
    for ledger_id, student_id, paid, balance in lines:
        if balance <= ZERO:
            continue
        updates.append({"id": ledger_id, "amount_due": paid})
        waived_total += balance
        touched.add(student_id)
        log_audit(
            db,
            action="fee_waived",
            actor_id=actor_id,
            student_id=student_id,
            amount=balance,
            ref=ledger_id,
            detail=f"Waived {rupee(balance)} — {assignment.fee_label} (misc assignment cancelled)",
        )
    if updates:
        db.execute(update(FeeLedger), updates)

    assignment.status = "cancelled"
    assignment.cancelled_by = actor_id
    assignment.cancelled_reason = reason
    log_audit(
        db,
        action="misc_assignment_cancelled",
        actor_id=actor_id,
        amount=waived_total,
        ref=assignment.id,
        detail=(
            f"{assignment.fee_label} assignment cancelled — {rupee(waived_total)} unpaid "
            f"waived across {len(touched)} student{'s' if len(touched) != 1 else ''}. {reason}"
        ),
    )
    db.flush()

    # A dropout whose last due was this charge is now cleared. Only students
    # mid-dropout can move, so skip the rest rather than load each one.
    if touched:
        movable = db.execute(
            select(Student.id).where(
                Student.id.in_(touched), Student.status.not_in(RECONCILE_EXEMPT_STATUSES)
            )
        ).scalars()
        for student_id in movable:
            reconcile_dropout_status(db, student_id)


# --------------------------------------------------------------------------
# Reads
# --------------------------------------------------------------------------

def list_misc_assignments(db: Session, pp: PageParams) -> dict:
    totals = (
        select(
            FeeLedger.misc_assignment_id.label("assignment_id"),
            func.sum(VFeeStatus.amount_due).label("total_due"),
            func.sum(VFeeStatus.amount_paid).label("total_collected"),
            func.sum(VFeeStatus.balance).label("outstanding"),
            func.count().filter(VFeeStatus.payment_status == "paid").label("paid_count"),
        )
        .join(VFeeStatus, VFeeStatus.ledger_id == FeeLedger.id)
        .where(FeeLedger.misc_assignment_id.is_not(None))
        .group_by(FeeLedger.misc_assignment_id)
        .subquery("assignment_totals")
    )
    stmt = (
        select(
            MiscFeeAssignment,
            User.name,
            func.coalesce(totals.c.total_due, ZERO),
            func.coalesce(totals.c.total_collected, ZERO),
            func.coalesce(totals.c.outstanding, ZERO),
            func.coalesce(totals.c.paid_count, 0),
        )
        .join(User, MiscFeeAssignment.created_by == User.id)
        .outerjoin(totals, totals.c.assignment_id == MiscFeeAssignment.id)
        .order_by(MiscFeeAssignment.created_at.desc(), MiscFeeAssignment.id)
    )
    total = _count(db, stmt)
    rows = db.execute(stmt.offset(pp.offset).limit(pp.page_size)).all()
    items = [
        {
            "id": a.id,
            "misc_fee_type_code": a.misc_fee_type_code,
            "fee_label": a.fee_label,
            "amount": a.amount,
            "due_date": a.due_date,
            "note": a.note,
            "filters": a.filters,
            "student_count": a.student_count,
            "status": a.status,
            "created_by_name": created_by_name,
            "created_at": a.created_at,
            "cancelled_reason": a.cancelled_reason,
            "total_due": due,
            "total_collected": collected,
            "outstanding": outstanding,
            "paid_count": paid_count,
        }
        for a, created_by_name, due, collected, outstanding, paid_count in rows
    ]
    return page_of(items, total, pp)


def assignment_students(
    db: Session, assignment_id: str, pp: PageParams, payment_status: str | None = None
) -> dict:
    if db.get(MiscFeeAssignment, assignment_id) is None:
        raise ApiError("Misc assignment not found.", status_code=404)

    stmt = (
        select(
            FeeLedger.id.label("ledger_id"),
            Student.id.label("student_id"),
            Student.name.label("student_name"),
            STUDENT_REF.label("student_ref"),
            Student.phone.label("phone"),
            Student.guardian_phone.label("guardian_phone"),
            Course.name.label("course"),
            AcademicBatch.batch_name.label("batch_name"),
            Student.status.label("student_status"),
            VFeeStatus.amount_due.label("amount_due"),
            VFeeStatus.amount_paid.label("amount_paid"),
            VFeeStatus.balance.label("balance"),
            VFeeStatus.payment_status.label("payment_status"),
        )
        .join(VFeeStatus, VFeeStatus.ledger_id == FeeLedger.id)
        .join(Student, FeeLedger.student_id == Student.id)
        .join(AcademicBatch, Student.batch_id == AcademicBatch.id)
        .join(Course, AcademicBatch.course_id == Course.id)
        .where(FeeLedger.misc_assignment_id == assignment_id)
        .order_by(Student.name, Student.id)
    )
    if payment_status:
        stmt = stmt.where(VFeeStatus.payment_status == payment_status)
    total = _count(db, stmt)
    rows = db.execute(stmt.offset(pp.offset).limit(pp.page_size)).mappings().all()
    return page_of([dict(r) for r in rows], total, pp)
