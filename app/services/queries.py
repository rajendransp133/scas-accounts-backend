"""Read models. Everything the pages render, joined and derived server-side.

This is the port of the query half of the frontend's `lib/fees.ts` — the shapes
returned here match `FeeStatusPivotRow`, `CollectionRow` and `GroupedReceipt` in
`lib/api.ts`, so the pages keep their filters and CSV exports aligned.
"""

from collections import defaultdict
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal

from sqlalchemy import (
    Select,
    String,
    case,
    exists,
    func,
    literal,
    null,
    or_,
    select,
    union,
    union_all,
)
from sqlalchemy.orm import Session

from app.core.errors import ApiError
from app.schemas.common import PageParams, page_of
from app.models import (
    AcademicBatch,
    AuditLog,
    CancellationRequest,
    Course,
    Department,
    FeeLedger,
    FeeReceipt,
    FeeStructure,
    FeeTypeDef,
    MiscFeeAssignment,
    MiscFeeType,
    MiscReceipt,
    Student,
    StudentStatusHistory,
    Teacher,
    User,
)
from app.models.views import VFeeStatus
from app.models.enums import DROPOUT_STATUSES
from app.services.audit import fee_type_label
from app.services.fees import ZERO, fee_lines_for_semester, final_semester, resolve_fee_structure

# roll number once confirmed, else the application number
STUDENT_REF = func.coalesce(Student.roll_no, Student.application_no)


def _count(db: Session, stmt: Select) -> int:
    """Row count of a filtered statement, ignoring its ORDER BY."""
    return db.execute(
        select(func.count()).select_from(stmt.order_by(None).subquery())
    ).scalar_one()


def _student_context() -> Select:
    """student → batch → course → department, the join behind every read model."""
    return (
        select(Student, AcademicBatch, Course, Department)
        .join(AcademicBatch, Student.batch_id == AcademicBatch.id)
        .join(Course, AcademicBatch.course_id == Course.id)
        .join(Department, Course.dept_id == Department.id)
    )


# --------------------------------------------------------------------------
# Students
# --------------------------------------------------------------------------

def list_students(
    db: Session,
    pp: PageParams,
    *,
    search: str | None = None,
    dept_id: str | None = None,
    course_id: str | None = None,
    batch_id: str | None = None,
    status: str | None = None,
    ref_teacher_id: str | None = None,
) -> dict:
    # Outer join — students admitted before reference teachers existed have none.
    stmt = _student_context().outerjoin(
        Teacher, Student.ref_teacher_id == Teacher.id
    ).add_columns(Teacher.name)

    if search:
        like = f"%{search.strip()}%"
        stmt = stmt.where(
            or_(
                Student.name.ilike(like),
                Student.roll_no.ilike(like),
                Student.application_no.ilike(like),
            )
        )
    if dept_id:
        stmt = stmt.where(Department.id == dept_id)
    if course_id:
        stmt = stmt.where(Course.id == course_id)
    if batch_id:
        stmt = stmt.where(AcademicBatch.id == batch_id)
    if status:
        stmt = stmt.where(Student.status == status)
    if ref_teacher_id:
        stmt = stmt.where(Student.ref_teacher_id == ref_teacher_id)

    stmt = stmt.order_by(Student.name, Student.id)
    total = _count(db, stmt)
    rows = db.execute(stmt.offset(pp.offset).limit(pp.page_size)).all()

    # One grouped pass over the view instead of a balance query per student —
    # scoped to the page actually returned, so a filtered list doesn't pay
    # for a college-wide aggregation.
    ids = [student.id for student, *_ in rows]
    balances = (
        dict(
            db.execute(
                select(VFeeStatus.student_id, func.sum(VFeeStatus.balance))
                .where(VFeeStatus.student_id.in_(ids))
                .group_by(VFeeStatus.student_id)
            ).all()
        )
        if ids
        else {}
    )

    out = []
    for student, batch, course, dept, teacher_name in rows:
        out.append(
            {
                **_student_dict(student),
                "student_ref": student.roll_no or student.application_no,
                "department": dept.name,
                "dept_id": dept.id,
                "course": course.name,
                "course_code": course.code,
                "course_id": course.id,
                "batch_name": batch.batch_name,
                "balance": balances.get(student.id, ZERO),
                "ref_teacher_name": teacher_name,
            }
        )
    return page_of(out, total, pp)


def _student_dict(s: Student) -> dict:
    return {
        "id": s.id,
        "batch_id": s.batch_id,
        "application_no": s.application_no,
        "roll_no": s.roll_no,
        "name": s.name,
        "current_semester": s.current_semester,
        "status": s.status,
        "admitted_on": s.admitted_on,
        "confirmed_on": s.confirmed_on,
        "graduated_on": s.graduated_on,
        "phone": s.phone,
        "email": s.email,
        "date_of_birth": s.date_of_birth,
        "gender": s.gender,
        "address": s.address,
        "guardian_name": s.guardian_name,
        "guardian_phone": s.guardian_phone,
        "aadhaar_no": s.aadhaar_no,
        "ref_teacher_id": s.ref_teacher_id,
    }


def student_detail(db: Session, student_id: str) -> dict:
    """The whole /students/[id] hub in one round trip — the page renders every
    block below, and fetching them separately would be six waterfall requests."""
    row = db.execute(_student_context().where(Student.id == student_id)).one_or_none()
    if row is None:
        raise ApiError("Student not found.", status_code=404)
    student, batch, course, dept = row

    ledgers = _ledger_rows(db, student_id)
    total_due = sum((l["amount_due"] for l in ledgers), ZERO)
    total_paid = sum((l["amount_paid"] for l in ledgers), ZERO)

    receipts = _grouped_receipts(db, student_id=student_id)

    misc = db.execute(
        select(MiscReceipt)
        .where(MiscReceipt.student_id == student_id)
        .order_by(MiscReceipt.paid_on.desc())
    ).scalars().all()
    # Ad-hoc misc receipts are their own total — folding them into total_paid
    # would make a student's Paid exceed their Due. A misc receipt that settles a
    # misc due is already inside total_paid (via the view), so it is left out.
    misc_collected = sum(
        (m.amount for m in misc if m.status == "active" and m.ledger_id is None), ZERO
    )

    history = db.execute(
        select(StudentStatusHistory)
        .where(StudentStatusHistory.student_id == student_id)
        .order_by(StudentStatusHistory.changed_on.desc())
    ).scalars().all()

    audit = db.execute(
        select(AuditLog, User.name)
        .outerjoin(User, AuditLog.actor_id == User.id)
        .where(AuditLog.student_id == student_id)
        .order_by(AuditLog.at.desc())
    ).all()

    # The one-time fee charged on the way out. Surfaced here so the dropout modal
    # can tell the operator what they are *not* able to waive.
    exit_fee = resolve_fee_structure(db, course.id, batch.id, None, "dropout_processing")

    teacher = (
        db.get(Teacher, student.ref_teacher_id) if student.ref_teacher_id else None
    )

    return {
        "student": _student_dict(student),
        "student_ref": student.roll_no or student.application_no,
        "department": dept.name,
        "dept_id": dept.id,
        "course": course.name,
        "course_id": course.id,
        "batch_name": batch.batch_name,
        "ref_teacher_name": teacher.name if teacher else None,
        "final_semester": final_semester(course),
        "dropout_fee": exit_fee.amount if exit_fee else ZERO,
        "ledgers": ledgers,
        "total_due": total_due,
        "total_paid": total_paid,
        "balance": total_due - total_paid,
        "receipts": receipts,
        "misc_receipts": [_misc_dict(m) for m in misc],
        "misc_collected": misc_collected,
        "status_history": [
            {
                "id": h.id,
                "student_id": h.student_id,
                "from_status": h.from_status,
                "to_status": h.to_status,
                "changed_on": h.changed_on,
                "reason": h.reason,
            }
            for h in history
        ],
        "audit": [
            {
                "id": a.id,
                "action": a.action,
                "student_id": a.student_id,
                "actor_id": a.actor_id,
                "actor_name": actor_name,
                "at": a.at,
                "detail": a.detail,
                "amount": a.amount,
                "ref": a.ref,
            }
            for a, actor_name in audit
        ],
    }


def _misc_dict(m: MiscReceipt) -> dict:
    return {
        "id": m.id,
        "student_id": m.student_id,
        "fee_label": m.fee_label,
        "misc_fee_type_code": m.misc_fee_type_code,
        "ledger_id": m.ledger_id,
        "amount": m.amount,
        "concession": m.concession,
        "receipt_no": m.receipt_no,
        "paid_on": m.paid_on,
        "mode": m.mode,
        "upi_txn_time": m.upi_txn_time,
        "upi_payee_name": m.upi_payee_name,
        "upi_txn_id": m.upi_txn_id,
        "status": m.status,
        "cancelled_reason": m.cancelled_reason,
        "cancelled_by": m.cancelled_by,
    }


def _ledger_rows(db: Session, student_id: str) -> list[dict]:
    """A student's ledger lines with their derived state, from the view."""
    rows = db.execute(
        select(FeeLedger, VFeeStatus, MiscFeeAssignment.fee_label)
        .join(VFeeStatus, VFeeStatus.ledger_id == FeeLedger.id)
        .outerjoin(MiscFeeAssignment, FeeLedger.misc_assignment_id == MiscFeeAssignment.id)
        .where(FeeLedger.student_id == student_id)
        # One-time fees (semester NULL) sort last, as they do in the UI today.
        .order_by(func.coalesce(FeeLedger.semester_number, 99), FeeLedger.fee_type)
    ).all()

    return [
        {
            "id": l.id,
            "student_id": l.student_id,
            "fee_structure_id": l.fee_structure_id,
            "misc_assignment_id": l.misc_assignment_id,
            "fee_type": l.fee_type,
            "label": misc_label,
            "semester_number": l.semester_number,
            "amount_due": l.amount_due,
            "due_date": l.due_date,
            "amount_paid": v.amount_paid,
            "balance": v.balance,
            "payment_status": v.payment_status,
        }
        for l, v, misc_label in rows
    ]


# --------------------------------------------------------------------------
# Receipts
# --------------------------------------------------------------------------

def _pending_cancellations(db: Session, kind: str, receipt_nos: list[str]) -> set[str]:
    """Which of these receipts have a PENDING cancellation request — one IN
    query per list, so a page of receipts costs one extra round trip."""
    if not receipt_nos:
        return set()
    return set(
        db.execute(
            select(CancellationRequest.receipt_no).where(
                CancellationRequest.kind == kind,
                CancellationRequest.status == "pending",
                CancellationRequest.receipt_no.in_(receipt_nos),
            )
        ).scalars()
    )


def _receipt_join(stmt: Select) -> Select:
    """receipt → ledger → student → batch → course, shared by the row select and
    the group-limit subquery so both see identical filters."""
    return (
        stmt.join(FeeLedger, FeeReceipt.ledger_id == FeeLedger.id)
        .join(Student, FeeLedger.student_id == Student.id)
        .join(AcademicBatch, Student.batch_id == AcademicBatch.id)
        .join(Course, AcademicBatch.course_id == Course.id)
    )


def _receipt_filters(
    *,
    student_id: str | None = None,
    receipt_nos: list[str] | None = None,
    search: str | None = None,
) -> list:
    filters = []
    if student_id:
        filters.append(Student.id == student_id)
    if receipt_nos is not None:
        filters.append(FeeReceipt.receipt_no.in_(receipt_nos))
    if search:
        like = f"%{search.strip()}%"
        filters.append(
            or_(
                FeeReceipt.receipt_no.ilike(like),
                Student.name.ilike(like),
                Student.roll_no.ilike(like),
                Student.application_no.ilike(like),
            )
        )
    return filters


def _grouped_receipts(
    db: Session,
    *,
    student_id: str | None = None,
    search: str | None = None,
    receipt_nos: list[str] | None = None,
) -> list[dict]:
    """Collapse fee-receipt rows into one entry per receipt number, newest first.

    `receipt_nos` narrows to specific receipts (a print, a payment response, a
    pre-paged list).
    """
    filters = _receipt_filters(
        student_id=student_id,
        receipt_nos=receipt_nos,
        search=search,
    )

    stmt = (
        _receipt_join(
            select(FeeReceipt, FeeLedger, Student, AcademicBatch, Course, MiscFeeAssignment.fee_label)
        )
        .outerjoin(MiscFeeAssignment, FeeLedger.misc_assignment_id == MiscFeeAssignment.id)
        .where(*filters)
    )

    stmt = stmt.order_by(FeeReceipt.paid_on.desc())

    groups: dict[str, dict] = {}
    for receipt, ledger, student, batch, course, misc_label in db.execute(stmt).all():
        group = groups.get(receipt.receipt_no)
        if group is None:
            group = {
                "receipt_no": receipt.receipt_no,
                "paid_on": receipt.paid_on,
                "mode": receipt.mode,
                "upi_txn_time": receipt.upi_txn_time,
                "upi_payee_name": receipt.upi_payee_name,
                "upi_txn_id": receipt.upi_txn_id,
                "status": receipt.status,
                "cancelled_reason": receipt.cancelled_reason,
                "student_id": student.id,
                "student_name": student.name,
                "student_ref": student.roll_no or student.application_no,
                "course": course.name,
                "batch_name": batch.batch_name,
                "total": ZERO,
                "lines": [],
            }
            groups[receipt.receipt_no] = group

        group["total"] += receipt.amount_paid
        group["lines"].append(
            {
                "id": receipt.id,
                "ledger_id": receipt.ledger_id,
                "fee_type": ledger.fee_type,
                "label": misc_label,
                "semester_number": ledger.semester_number,
                "amount_paid": receipt.amount_paid,
            }
        )

    pending = _pending_cancellations(db, "fee", list(groups))
    for no, group in groups.items():
        group["cancel_requested"] = no in pending

    return sorted(groups.values(), key=lambda g: g["paid_on"], reverse=True)


def list_receipts(db: Session, pp: PageParams, search: str | None = None) -> dict:
    """Paginated by receipt *group* — a page of N receipts, however many fee
    lines each carries. A row-level OFFSET/LIMIT would split a multi-line
    receipt across pages, so the page is taken over receipt numbers first."""
    filters = _receipt_filters(search=search)
    nos_q = (
        _receipt_join(select(FeeReceipt.receipt_no))
        .where(*filters)
        .group_by(FeeReceipt.receipt_no)
        .order_by(func.max(FeeReceipt.paid_on).desc())
    )
    total = _count(db, nos_q)
    nos = list(db.execute(nos_q.offset(pp.offset).limit(pp.page_size)).scalars())
    items = _grouped_receipts(db, receipt_nos=nos) if nos else []
    return page_of(items, total, pp)


def receipt_group(db: Session, receipt_no: str) -> dict:
    """One grouped receipt, fetched by its number — not by scanning the list."""
    groups = _grouped_receipts(db, receipt_nos=[receipt_no])
    if not groups:
        raise ApiError(f"Receipt {receipt_no} not found.", status_code=404)
    return groups[0]


def receipt_document(db: Session, receipt_no: str) -> dict:
    """Exactly the props `components/pdf/receiptDocs.tsx` takes — so the PDF layer
    needs no changes at all."""
    g = receipt_group(db, receipt_no)
    return {
        "receiptNo": g["receipt_no"],
        "date": g["paid_on"].isoformat(),
        "studentName": g["student_name"],
        "rollNo": g["student_ref"],
        "course": g["course"],
        "batch": g["batch_name"],
        "mode": g["mode"],
        "upi_txn_time": g["upi_txn_time"].isoformat() if g["upi_txn_time"] else None,
        "upi_payee_name": g["upi_payee_name"],
        "upi_txn_id": g["upi_txn_id"],
        "lines": [
            {
                "fee_type": line["fee_type"],
                "label": line["label"],
                "semester_number": line["semester_number"],
                "amount": line["amount_paid"],
            }
            for line in g["lines"]
        ],
        "total": g["total"],
        "cancelled": g["status"] == "cancelled",
    }


def list_misc_receipts(
    db: Session,
    pp: PageParams,
    search: str | None = None,
    misc_fee_type_code: str | None = None,
) -> dict:
    stmt = (
        select(MiscReceipt, Student)
        .join(Student, MiscReceipt.student_id == Student.id)
        .order_by(MiscReceipt.paid_on.desc())
    )
    if misc_fee_type_code:
        stmt = stmt.where(MiscReceipt.misc_fee_type_code == misc_fee_type_code)
    if search:
        like = f"%{search.strip()}%"
        stmt = stmt.where(
            or_(
                MiscReceipt.receipt_no.ilike(like),
                MiscReceipt.fee_label.ilike(like),
                Student.name.ilike(like),
                Student.roll_no.ilike(like),
                Student.application_no.ilike(like),
            )
        )

    total = _count(db, stmt)
    rows = db.execute(stmt.offset(pp.offset).limit(pp.page_size)).all()
    pending = _pending_cancellations(db, "misc", [m.receipt_no for m, _ in rows])
    items = [
        {
            **_misc_dict(m),
            "cancel_requested": m.receipt_no in pending,
            "student_name": s.name,
            "student_ref": s.roll_no or s.application_no,
        }
        for m, s in rows
    ]
    return page_of(items, total, pp)


def misc_receipt_row(db: Session, receipt_id: str) -> dict:
    """One misc receipt with its student joined on — what create and cancel return
    so the client can print without a second round trip."""
    row = db.execute(
        select(MiscReceipt, Student)
        .join(Student, MiscReceipt.student_id == Student.id)
        .where(MiscReceipt.id == receipt_id)
    ).one_or_none()
    if row is None:
        raise ApiError("Misc receipt not found.", status_code=404)

    receipt, student = row
    pending = _pending_cancellations(db, "misc", [receipt.receipt_no])
    return {
        **_misc_dict(receipt),
        "cancel_requested": receipt.receipt_no in pending,
        "student_name": student.name,
        "student_ref": student.roll_no or student.application_no,
    }


# --------------------------------------------------------------------------
# Reports
# --------------------------------------------------------------------------

def fee_status(
    db: Session,
    pp: PageParams,
    *,
    student_id: str | None = None,
    dept_id: list[str] | None = None,
    course_id: list[str] | None = None,
    batch_id: list[str] | None = None,
    semester: list[int] | None = None,
    payment_status: str | None = None,
    student_status: str | None = None,
    ref_teacher_id: str | None = None,
    search: str | None = None,
    misc_fee_type: list[str] | None = None,
) -> dict:
    """The reporting view, paginated **by student**: a page carries `page_size`
    students' pivot rows, while the summary and column set are computed in SQL
    over the FULL filtered result — the report's totals must not shrink to the
    visible page.

    Deliberately NOT filtered to active students by default — a dropout or a
    graduate who left owing money must still surface in the outstanding report.
    """
    conds = []
    if student_id:
        conds.append(Student.id == student_id)
    if dept_id:
        conds.append(Department.id.in_(dept_id))
    if course_id:
        conds.append(Course.id.in_(course_id))
    if batch_id:
        conds.append(AcademicBatch.id.in_(batch_id))
    if semester:
        conds.append(FeeLedger.semester_number.in_(semester))
    if payment_status:
        conds.append(VFeeStatus.payment_status == payment_status)
    if student_status:
        conds.append(Student.status == student_status)
    if ref_teacher_id:
        conds.append(Student.ref_teacher_id == ref_teacher_id)
    if search:
        like = f"%{search.strip()}%"
        conds.append(
            or_(
                Student.name.ilike(like),
                Student.roll_no.ilike(like),
                Student.application_no.ilike(like),
            )
        )
    if misc_fee_type:
        # Narrows the report to the misc-assignment lines of these purposes —
        # with payment_status=unpaid, "who hasn't paid the ID card fee", across
        # every assignment of that type, with totals for that fee alone.
        conds.append(
            FeeLedger.misc_assignment_id.in_(
                select(MiscFeeAssignment.id).where(
                    MiscFeeAssignment.misc_fee_type_code.in_(misc_fee_type)
                )
            )
        )

    def joined(sel: Select) -> Select:
        return (
            sel.select_from(FeeLedger)
            .join(VFeeStatus, VFeeStatus.ledger_id == FeeLedger.id)
            .join(Student, FeeLedger.student_id == Student.id)
            .join(AcademicBatch, Student.batch_id == AcademicBatch.id)
            .join(Course, AcademicBatch.course_id == Course.id)
            .join(Department, Course.dept_id == Department.id)
            .where(*conds)
        )

    # --- the page: which students are on it -------------------------------
    total_students = db.execute(
        joined(select(func.count(func.distinct(Student.id))))
    ).scalar_one()
    page_ids = list(
        db.execute(
            joined(select(Student.id, Student.name))
            .distinct()
            .order_by(Student.name, Student.id)
            .offset(pp.offset)
            .limit(pp.page_size)
        ).scalars()
    )

    rows: list[dict] = []
    if page_ids:
        detail = (
            joined(
                select(
                    FeeLedger,
                    VFeeStatus,
                    Student,
                    AcademicBatch,
                    Course,
                    Department,
                    MiscFeeAssignment.misc_fee_type_code,
                )
            )
            .outerjoin(MiscFeeAssignment, MiscFeeAssignment.id == FeeLedger.misc_assignment_id)
            .where(Student.id.in_(page_ids))
            .order_by(Student.name, Student.id, FeeLedger.semester_number, FeeLedger.fee_type)
        )
        for ledger, v, student, batch, course, dept, misc_code in db.execute(detail).all():
            rows.append(
                {
                    "student_id": student.id,
                    "student_ref": student.roll_no or student.application_no,
                    "student_name": student.name,
                    "student_status": student.status,
                    "phone": student.phone,
                    "guardian_phone": student.guardian_phone,
                    "department": dept.name,
                    "course": course.name,
                    "batch_name": batch.batch_name,
                    "semester_number": ledger.semester_number,
                    "fee_type": ledger.fee_type,
                    "amount_due": ledger.amount_due,
                    "amount_paid": v.amount_paid,
                    "balance": v.balance,
                    "payment_status": v.payment_status,
                    "ledger_id": ledger.id,
                    # Set only on a bulk misc-assignment line: its misc type.
                    "misc_type": misc_code,
                    "dept_id": dept.id,
                    "course_id": course.id,
                    "batch_id": batch.id,
                }
            )

    misc_by_student = _misc_collected_by_student(db, set(page_ids))

    # --- full-set aggregates (never page-scoped) ---------------------------
    by_status = {"unpaid": 0, "partial": 0, "paid": 0}
    for status_name, n in db.execute(
        joined(select(VFeeStatus.payment_status, func.count())).group_by(
            VFeeStatus.payment_status
        )
    ).all():
        by_status[status_name] = n

    departments = sorted(
        (
            {
                "department": name,
                "due": due,
                "collected": collected,
                "outstanding": due - collected,
            }
            for name, due, collected in db.execute(
                joined(
                    select(
                        Department.name,
                        func.coalesce(func.sum(VFeeStatus.amount_due), 0),
                        func.coalesce(func.sum(VFeeStatus.amount_paid), 0),
                    )
                ).group_by(Department.name)
            ).all()
        ),
        key=lambda d: d["outstanding"],
        reverse=True,
    )
    # The grand totals are the department rows summed — no extra view scan.
    total_due = sum((d["due"] for d in departments), ZERO)
    total_collected = sum((d["collected"] for d in departments), ZERO)

    # Same filtered set minus the dropout leg — an *extra* cut for the
    # "Outstanding (excl. dropouts)" card, never a replacement for the
    # everything-included totals (invariant #7).
    nd_due, nd_paid = db.execute(
        joined(
            select(
                func.coalesce(func.sum(VFeeStatus.amount_due), 0),
                func.coalesce(func.sum(VFeeStatus.amount_paid), 0),
            )
        ).where(Student.status.not_in(DROPOUT_STATUSES))
    ).one()

    # Misc totals cover every filtered student, not just the page — same
    # invariant-#10 separation as the per-row figure.
    filtered_students = joined(select(Student.id)).distinct().scalar_subquery()
    # Ad-hoc misc receipts only: one that settles a misc due is a ledger
    # payment, counted below through the view — never twice.
    total_misc_receipts = db.execute(
        select(func.coalesce(func.sum(MiscReceipt.amount), 0)).where(
            MiscReceipt.status == "active",
            MiscReceipt.ledger_id.is_(None),
            MiscReceipt.student_id.in_(filtered_students),
        )
    ).scalar_one()
    # What has been paid against bulk-assigned misc dues in the filtered set
    # (by the misc receipts that settle them). Those are ledger payments, so
    # this is already inside totalCollected — it is *shown* under Misc
    # Collected, never added to the overall total again.
    misc_assigned_paid = db.execute(
        joined(select(func.coalesce(func.sum(VFeeStatus.amount_paid), 0))).where(
            FeeLedger.misc_assignment_id.is_not(None)
        )
    ).scalar_one()
    total_misc = total_misc_receipts + misc_assigned_paid

    # The misc types collected anywhere in the filtered set — the columns the
    # Misc Collected group expands into, never just the visible page's.
    # Both sources: misc receipts, and the types of bulk-assigned misc dues.
    misc_key, misc_label = _misc_key_label()
    receipt_types = select(misc_key.label("code"), misc_label.label("label")).select_from(
        MiscReceipt
    ).outerjoin(MiscFeeType, MiscFeeType.code == MiscReceipt.misc_fee_type_code).where(
        MiscReceipt.status == "active",
        MiscReceipt.ledger_id.is_(None),
        MiscReceipt.student_id.in_(filtered_students),
    )
    assigned_types = (
        joined(select(MiscFeeType.code.label("code"), MiscFeeType.label.label("label")))
        .join(MiscFeeAssignment, MiscFeeAssignment.id == FeeLedger.misc_assignment_id)
        .join(MiscFeeType, MiscFeeType.code == MiscFeeAssignment.misc_fee_type_code)
    )
    both = union(receipt_types, assigned_types).subquery()
    misc_type_columns = [
        {"code": k, "label": lbl}
        for k, lbl in db.execute(
            select(both.c.code, both.c.label).order_by(both.c.label)
        ).all()
    ]

    codes = set(
        db.execute(joined(select(FeeLedger.fee_type)).distinct()).scalars()
    )

    return {
        "rows": _pivot_by_student_semester(rows, misc_by_student),
        "fee_type_columns": _fee_type_columns(db, codes),
        "misc_type_columns": misc_type_columns,
        "summary": {
            "totalDue": total_due,
            "totalCollected": total_collected,
            "totalOutstanding": total_due - total_collected,
            "totalOutstandingExclDropouts": nd_due - nd_paid,
            "totalMiscCollected": total_misc,
            # Assigned-misc payments are already in total_collected.
            "totalOverallCollected": total_collected + total_misc_receipts,
            "byDepartment": departments,
            "byPaymentStatus": by_status,
        },
        "total": total_students,
        "page": pp.page,
        "page_size": pp.page_size,
    }


def _misc_key_label():
    """A misc receipt's report column: its defined type, or — for legacy rows
    without one — its fee_label snapshot, so nothing lumps into an "other"."""
    return (
        func.coalesce(MiscReceipt.misc_fee_type_code, MiscReceipt.fee_label),
        func.coalesce(MiscFeeType.label, MiscReceipt.fee_label),
    )


def _misc_collected_by_student(
    db: Session, student_ids: set[str]
) -> dict[str, dict[str, Decimal]]:
    """Active misc receipt totals per student, per misc type key — kept apart
    from the ledger-driven Due/Paid/Balance so a report row's Paid can never
    exceed its Due (invariant #10). Scoped to the students already narrowed by
    the caller's dept/course/batch/search/status filters; there is no semester
    or fee-type dimension to apply here, since a misc receipt carries neither."""
    if not student_ids:
        return {}
    key, _ = _misc_key_label()
    rows = db.execute(
        select(MiscReceipt.student_id, key, func.sum(MiscReceipt.amount))
        .where(
            MiscReceipt.student_id.in_(student_ids),
            MiscReceipt.status == "active",
            # Receipts settling a misc due reach the row through its ledger
            # line (the pivot's misc_type), so only ad-hoc ones are added here.
            MiscReceipt.ledger_id.is_(None),
        )
        .group_by(MiscReceipt.student_id, key)
    ).all()
    totals: dict[str, dict[str, Decimal]] = defaultdict(dict)
    for student_id, k, amount in rows:
        totals[student_id][k] = amount
    return dict(totals)


def _pivot_by_student_semester(
    rows: list[dict], misc_by_student: dict[str, dict[str, Decimal]] | None = None
) -> list[dict]:
    """One row per (student, semester) for the report table — collapses the
    ledger-line rows into a per-fee-type breakdown (keyed by fee type code)
    plus a total, so a wide table can show fee types as column groups instead
    of as more rows. `rows` is already ordered by student name / semester /
    fee type, so a group's lines are contiguous — a plain dict keyed by
    (student_id, semester_number) preserves that order (first-seen)."""
    misc_by_student = misc_by_student or {}
    groups: dict[tuple[str, int | None], dict] = {}
    for r in rows:
        key = (r["student_id"], r["semester_number"])
        g = groups.get(key)
        if g is None:
            g = {
                "student_id": r["student_id"],
                "student_ref": r["student_ref"],
                "student_name": r["student_name"],
                "student_status": r["student_status"],
                "phone": r["phone"],
                "guardian_phone": r["guardian_phone"],
                "department": r["department"],
                "course": r["course"],
                "batch_name": r["batch_name"],
                "semester_number": r["semester_number"],
                "dept_id": r["dept_id"],
                "course_id": r["course_id"],
                "batch_id": r["batch_id"],
                "fee_types": {},
                "total_due": ZERO,
                "total_paid": ZERO,
                "total_balance": ZERO,
                # Misc receipts: the same figure repeated on every semester
                # row of this student — they aren't semester-bound, so there's
                # no narrower place to put them, and they never feed
                # total_due/total_paid. Paid bulk-assigned misc dues are added
                # below on their own semester's row.
                "misc_types": dict(misc_by_student.get(r["student_id"], {})),
                "misc_receipts": sum(
                    misc_by_student.get(r["student_id"], {}).values(), ZERO
                ),
                "misc_collected": ZERO,
            }
            groups[key] = g
        g["fee_types"][r["fee_type"]] = {
            "amount_due": r["amount_due"],
            "amount_paid": r["amount_paid"],
            "balance": r["balance"],
            "payment_status": r["payment_status"],
            "ledger_id": r["ledger_id"],
        }
        g["total_due"] += r["amount_due"]
        g["total_paid"] += r["amount_paid"]
        g["total_balance"] += r["balance"]
        if r.get("misc_type") and r["amount_paid"] > ZERO:
            code = r["misc_type"]
            g["misc_types"][code] = g["misc_types"].get(code, ZERO) + r["amount_paid"]

    for g in groups.values():
        g["total_status"] = _ledger_status(g["total_due"], g["total_paid"])
        receipts = g.pop("misc_receipts")
        g["misc_collected"] = sum(g["misc_types"].values(), ZERO)
        # total_paid already includes paid assigned-misc dues; only the
        # receipts are added, so nothing is counted twice.
        g["total_collected"] = g["total_paid"] + receipts
    return list(groups.values())


def _ledger_status(due: Decimal, paid: Decimal) -> str:
    """The same unpaid/partial/paid rule `v_fee_status` applies per ledger line,
    applied here to a row's totals — a report aggregation, not a new rule."""
    if paid <= ZERO:
        return "unpaid"
    if paid < due:
        return "partial"
    return "paid"


def _fee_type_columns(db: Session, codes: set[str]) -> list[dict]:
    """Only the fee types actually present in the filtered result become
    columns — labelled and ordered the same way `GET /fee-types` is."""
    if not codes:
        return []
    labels = {
        d.code: d.label
        for d in db.execute(select(FeeTypeDef).where(FeeTypeDef.code.in_(codes))).scalars()
    }
    ordered = sorted(codes, key=lambda c: labels.get(c, fee_type_label(c)))
    return [{"code": c, "label": labels.get(c, fee_type_label(c))} for c in ordered]


# --------------------------------------------------------------------------
# Teacher referrals
# --------------------------------------------------------------------------

def _referral_students_subq(
    *,
    course_id: list[str] | None = None,
    batch_id: list[str] | None = None,
    student_status: str | None = None,
    payment_status: str | None = None,
):
    """One row per referred student with their fee totals summed off the view:
    (student_id, ref_teacher_id, status, due, paid). The optional
    payment_status filter applies the same unpaid/partial/paid rule as
    `_ledger_status`, on the per-student totals — a report aggregation, not a
    new rule."""
    stmt = (
        select(
            Student.id.label("student_id"),
            Student.ref_teacher_id.label("ref_teacher_id"),
            Student.status.label("status"),
            func.coalesce(func.sum(VFeeStatus.amount_due), 0).label("due"),
            func.coalesce(func.sum(VFeeStatus.amount_paid), 0).label("paid"),
        )
        .select_from(Student)
        # Outer join — a student with no ledger yet still counts as referred.
        .outerjoin(VFeeStatus, VFeeStatus.student_id == Student.id)
        .join(AcademicBatch, Student.batch_id == AcademicBatch.id)
        .where(Student.ref_teacher_id.is_not(None))
        .group_by(Student.id)
    )
    if course_id:
        stmt = stmt.where(AcademicBatch.course_id.in_(course_id))
    if batch_id:
        stmt = stmt.where(AcademicBatch.id.in_(batch_id))
    if student_status:
        stmt = stmt.where(Student.status == student_status)

    subq = stmt.subquery("referral_students")
    if payment_status:
        derived = case(
            (subq.c.paid <= 0, "unpaid"),
            (subq.c.paid < subq.c.due, "partial"),
            else_="paid",
        )
        subq = (
            select(subq).where(derived == payment_status).subquery("referral_students_f")
        )
    return subq


def teacher_referrals(
    db: Session,
    pp: PageParams,
    *,
    dept_id: list[str] | None = None,
    course_id: list[str] | None = None,
    batch_id: list[str] | None = None,
    student_status: str | None = None,
    payment_status: str | None = None,
    search: str | None = None,
) -> dict:
    """One row per teacher with their referred students rolled up — who brought
    students in, how many dropped out, and how much of their referrals' fees is
    still unpaid. Teachers with no matching referrals stay in (LEFT JOIN, zero
    counts) so the report always covers the whole master. `summary` aggregates
    the FULL filtered set, never the page."""
    students = _referral_students_subq(
        course_id=course_id,
        batch_id=batch_id,
        student_status=student_status,
        payment_status=payment_status,
    )

    base = (
        select(
            Teacher.id.label("teacher_id"),
            Teacher.name.label("teacher_name"),
            Teacher.phone.label("teacher_phone"),
            Department.name.label("dept_name"),
            func.count(students.c.student_id).label("referred"),
            func.coalesce(
                func.sum(case((students.c.status == "active", 1), else_=0)), 0
            ).label("active"),
            func.coalesce(
                func.sum(case((students.c.status.in_(DROPOUT_STATUSES), 1), else_=0)), 0
            ).label("dropped_out"),
            func.coalesce(
                func.sum(case((students.c.due - students.c.paid > 0, 1), else_=0)), 0
            ).label("unpaid_students"),
            func.coalesce(func.sum(students.c.due), 0).label("total_due"),
            func.coalesce(func.sum(students.c.paid), 0).label("total_paid"),
        )
        .select_from(Teacher)
        .join(Department, Teacher.dept_id == Department.id)
        .outerjoin(students, students.c.ref_teacher_id == Teacher.id)
        .group_by(Teacher.id, Teacher.name, Teacher.phone, Department.name)
    )
    if dept_id:
        base = base.where(Department.id.in_(dept_id))
    if search:
        base = base.where(Teacher.name.ilike(f"%{search.strip()}%"))

    # Full-set aggregates over the teacher rows — the summary must not shrink
    # to the visible page.
    full = base.subquery("teacher_rows")
    (
        teachers_n,
        referred,
        dropped_out,
        unpaid_students,
        total_due,
        total_paid,
    ) = db.execute(
        select(
            func.count(),
            func.coalesce(func.sum(full.c.referred), 0),
            func.coalesce(func.sum(full.c.dropped_out), 0),
            func.coalesce(func.sum(full.c.unpaid_students), 0),
            func.coalesce(func.sum(full.c.total_due), 0),
            func.coalesce(func.sum(full.c.total_paid), 0),
        )
    ).one()

    page_rows = db.execute(
        base.order_by(
            func.count(students.c.student_id).desc(), Teacher.name, Teacher.id
        )
        .offset(pp.offset)
        .limit(pp.page_size)
    ).all()

    rows = [
        {
            "teacher_id": r.teacher_id,
            "teacher_name": r.teacher_name,
            "teacher_phone": r.teacher_phone,
            "dept_name": r.dept_name,
            "referred": r.referred,
            "active": r.active,
            "dropped_out": r.dropped_out,
            "unpaid_students": r.unpaid_students,
            "total_due": r.total_due,
            "total_paid": r.total_paid,
            "total_balance": r.total_due - r.total_paid,
        }
        for r in page_rows
    ]

    return {
        "rows": rows,
        "summary": {
            "teachers": teachers_n,
            "referred": referred,
            "dropped_out": dropped_out,
            "unpaid_students": unpaid_students,
            "total_due": total_due,
            "total_paid": total_paid,
            "total_balance": total_due - total_paid,
        },
        "total": teachers_n,
        "page": pp.page,
        "page_size": pp.page_size,
    }


def teacher_referral_students(
    db: Session,
    pp: PageParams,
    teacher_id: str,
    *,
    course_id: list[str] | None = None,
    batch_id: list[str] | None = None,
    student_status: str | None = None,
    payment_status: str | None = None,
) -> dict:
    """The drill-down under a teacher's row: their referred students with the
    same per-student totals the rollup counted, one page at a time."""
    if db.get(Teacher, teacher_id) is None:
        raise ApiError("Teacher not found.", status_code=404)

    students = _referral_students_subq(
        course_id=course_id,
        batch_id=batch_id,
        student_status=student_status,
        payment_status=payment_status,
    )
    stmt = (
        select(Student, AcademicBatch, Course, students.c.due, students.c.paid)
        .join(students, students.c.student_id == Student.id)
        .join(AcademicBatch, Student.batch_id == AcademicBatch.id)
        .join(Course, AcademicBatch.course_id == Course.id)
        .where(Student.ref_teacher_id == teacher_id)
        .order_by(Student.name, Student.id)
    )
    total = _count(db, stmt)
    items = [
        {
            "student_id": student.id,
            "student_ref": student.roll_no or student.application_no,
            "student_name": student.name,
            "status": student.status,
            "course": course.name,
            "batch_name": batch.batch_name,
            "current_semester": student.current_semester,
            "total_due": due,
            "total_paid": paid,
            "balance": due - paid,
            "payment_status": _ledger_status(due, paid),
        }
        for student, batch, course, due, paid in db.execute(
            stmt.offset(pp.offset).limit(pp.page_size)
        ).all()
    ]
    return page_of(items, total, pp)


def _collections_union(
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    mode: str | None = None,
    dept_id: list[str] | None = None,
    course_id: list[str] | None = None,
    batch_id: list[str] | None = None,
    semester: list[int] | None = None,
    kind: str | None = None,  # "fee" | "misc"
    fee_type: list[str] | None = None,
    misc_fee_type: list[str] | None = None,
    search: str | None = None,
):
    """Every ACTIVE collection — fee and misc receipts as one SQL UNION of
    aligned columns, fully filtered in the DB. Returns a subquery, or None when
    the filters exclude both kinds. Shared by the day-book and its summary."""

    def _scope(stmt: Select, paid_on, receipt_no, receipt_mode) -> Select:
        """Every filter lands in SQL — a date-ranged day-book must use the
        paid_on index, not materialize the whole table and sieve in Python."""
        if dept_id:
            stmt = stmt.where(Course.dept_id.in_(dept_id))
        if course_id:
            stmt = stmt.where(Course.id.in_(course_id))
        if batch_id:
            stmt = stmt.where(AcademicBatch.id.in_(batch_id))
        # Half-open UTC range, matching the old Python `paid_on.date()` compare.
        if date_from:
            stmt = stmt.where(paid_on >= datetime.combine(date_from, time.min, tzinfo=UTC))
        if date_to:
            stmt = stmt.where(
                paid_on < datetime.combine(date_to + timedelta(days=1), time.min, tzinfo=UTC)
            )
        if mode:
            stmt = stmt.where(receipt_mode == mode)
        if search:
            like = f"%{search.strip()}%"
            stmt = stmt.where(
                or_(
                    receipt_no.ilike(like),
                    Student.name.ilike(like),
                    Student.roll_no.ilike(like),
                    Student.application_no.ilike(like),
                )
            )
        return stmt

    selects = []

    if kind != "misc":
        fee_q = (
            select(
                FeeReceipt.id.label("id"),
                FeeReceipt.receipt_no.label("receipt_no"),
                literal("fee").label("kind"),
                FeeReceipt.paid_on.label("paid_on"),
                Student.id.label("student_id"),
                Student.name.label("student_name"),
                STUDENT_REF.label("student_ref"),
                Course.name.label("course"),
                AcademicBatch.id.label("batch_id"),
                AcademicBatch.batch_name.label("batch_name"),
                AcademicBatch.start_year.label("batch_start_year"),
                FeeLedger.semester_number.label("semester_number"),
                # The raw code — labelled for humans in Python on the page only.
                FeeLedger.fee_type.label("particulars"),
                FeeReceipt.amount_paid.label("amount"),
                FeeReceipt.mode.label("mode"),
                FeeReceipt.upi_txn_time.label("upi_txn_time"),
                FeeReceipt.upi_payee_name.label("upi_payee_name"),
                FeeReceipt.upi_txn_id.label("upi_txn_id"),
                exists(
                    select(1).where(
                        CancellationRequest.kind == "fee",
                        CancellationRequest.receipt_no == FeeReceipt.receipt_no,
                        CancellationRequest.status == "pending",
                    )
                ).label("cancel_requested"),
            )
            .join(FeeLedger, FeeReceipt.ledger_id == FeeLedger.id)
            .join(Student, FeeLedger.student_id == Student.id)
            .join(AcademicBatch, Student.batch_id == AcademicBatch.id)
            .join(Course, AcademicBatch.course_id == Course.id)
            .where(FeeReceipt.status == "active")
        )
        fee_q = _scope(fee_q, FeeReceipt.paid_on, FeeReceipt.receipt_no, FeeReceipt.mode)
        if semester:
            fee_q = fee_q.where(FeeLedger.semester_number.in_(semester))
        if fee_type:
            fee_q = fee_q.where(FeeLedger.fee_type.in_(fee_type))
        selects.append(fee_q)

    # Misc receipts carry no semester, so a semester filter excludes them all —
    # skip the branch rather than union-and-discard.
    if kind != "fee" and not semester:
        misc_q = (
            select(
                MiscReceipt.id.label("id"),
                MiscReceipt.receipt_no.label("receipt_no"),
                literal("misc").label("kind"),
                MiscReceipt.paid_on.label("paid_on"),
                Student.id.label("student_id"),
                Student.name.label("student_name"),
                STUDENT_REF.label("student_ref"),
                Course.name.label("course"),
                AcademicBatch.id.label("batch_id"),
                AcademicBatch.batch_name.label("batch_name"),
                AcademicBatch.start_year.label("batch_start_year"),
                null().label("semester_number"),
                MiscReceipt.fee_label.label("particulars"),
                MiscReceipt.amount.label("amount"),
                MiscReceipt.mode.label("mode"),
                MiscReceipt.upi_txn_time.label("upi_txn_time"),
                MiscReceipt.upi_payee_name.label("upi_payee_name"),
                MiscReceipt.upi_txn_id.label("upi_txn_id"),
                exists(
                    select(1).where(
                        CancellationRequest.kind == "misc",
                        CancellationRequest.receipt_no == MiscReceipt.receipt_no,
                        CancellationRequest.status == "pending",
                    )
                ).label("cancel_requested"),
            )
            .join(Student, MiscReceipt.student_id == Student.id)
            .join(AcademicBatch, Student.batch_id == AcademicBatch.id)
            .join(Course, AcademicBatch.course_id == Course.id)
            .where(MiscReceipt.status == "active")
        )
        misc_q = _scope(misc_q, MiscReceipt.paid_on, MiscReceipt.receipt_no, MiscReceipt.mode)
        if misc_fee_type:
            misc_q = misc_q.where(MiscReceipt.misc_fee_type_code.in_(misc_fee_type))
        selects.append(misc_q)

    if not selects:
        return None
    return union_all(*selects).subquery("collections")


def collections(
    db: Session,
    pp: PageParams,
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    mode: str | None = None,
    dept_id: list[str] | None = None,
    course_id: list[str] | None = None,
    batch_id: list[str] | None = None,
    semester: list[int] | None = None,
    kind: str | None = None,  # "fee" | "misc"
    fee_type: list[str] | None = None,
    misc_fee_type: list[str] | None = None,
    search: str | None = None,
) -> dict:
    """The day-book: every ACTIVE collection, fee and misc, merged as a SQL
    UNION so the page and the money totals both come straight from the DB.
    The totals always cover the FULL filtered set; only `rows` is a page."""
    u = _collections_union(
        date_from=date_from,
        date_to=date_to,
        mode=mode,
        dept_id=dept_id,
        course_id=course_id,
        batch_id=batch_id,
        semester=semester,
        kind=kind,
        fee_type=fee_type,
        misc_fee_type=misc_fee_type,
        search=search,
    )
    if u is None:
        return {
            "rows": [],
            "total": ZERO,
            "cash_total": ZERO,
            "upi_total": ZERO,
            "total_rows": 0,
            "page": pp.page,
            "page_size": pp.page_size,
        }

    total, cash_total, upi_total, total_rows = db.execute(
        select(
            func.coalesce(func.sum(u.c.amount), 0),
            func.coalesce(func.sum(case((u.c.mode == "cash", u.c.amount), else_=0)), 0),
            func.coalesce(func.sum(case((u.c.mode == "upi", u.c.amount), else_=0)), 0),
            func.count(),
        )
    ).one()

    page_rows = db.execute(
        select(u).order_by(u.c.paid_on.desc(), u.c.id).offset(pp.offset).limit(pp.page_size)
    ).mappings().all()

    rows = [
        {
            **dict(r),
            "particulars": fee_type_label(r["particulars"])
            if r["kind"] == "fee"
            else r["particulars"],
        }
        for r in page_rows
    ]

    return {
        "rows": rows,
        "total": total,
        "cash_total": cash_total,
        "upi_total": upi_total,
        "total_rows": total_rows,
        "page": pp.page,
        "page_size": pp.page_size,
    }


def collections_today(db: Session) -> dict:
    """Today's and this week's collections (UTC dates, Monday-start weeks) —
    the accounts-staff view, which deliberately carries nothing older than this
    week. Headline totals, a fee/misc split, one row per day of the week so far
    and a per-type breakdown — all aggregated in SQL over active receipts."""
    now = datetime.now(UTC)
    today_start = datetime.combine(now.date(), time.min, tzinfo=UTC)
    week_start = today_start - timedelta(days=today_start.weekday())

    u = _collections_union(date_from=week_start.date())
    is_today = u.c.paid_on >= today_start

    def money(cond=None):
        amount = u.c.amount if cond is None else case((cond, u.c.amount), else_=0)
        return func.coalesce(func.sum(amount), 0)

    def receipts(cond=None):
        no = u.c.receipt_no if cond is None else case((cond, u.c.receipt_no))
        return func.count(func.distinct(no))

    def period(cond=None) -> list:
        both = (lambda c: c) if cond is None else (lambda c: cond & c)
        return [
            money(cond),
            money(both(u.c.mode == "cash")),
            money(both(u.c.mode == "upi")),
            money(both(u.c.kind == "fee")),
            money(both(u.c.kind == "misc")),
            receipts(cond),
        ]

    def as_period(values) -> dict:
        total, cash, upi, fee, misc, n = values
        return {"total": total, "cash": cash, "upi": upi, "fee": fee, "misc": misc, "receipts": n}

    # The union is already scoped to this week; `is_today` narrows to today.
    row = db.execute(select(*period(is_today), *period())).one()

    day = func.to_char(u.c.paid_on, "YYYY-MM-DD")
    by_day_rows = {
        d: {"total": total, "cash": cash, "upi": upi, "receipts": n}
        for d, total, cash, upi, n in db.execute(
            select(
                day,
                money(),
                money(u.c.mode == "cash"),
                money(u.c.mode == "upi"),
                receipts(),
            ).group_by(day)
        ).all()
    }
    # Every day Monday → today, zero-filled, so a quiet day still shows.
    by_day = []
    d = week_start.date()
    while d <= now.date():
        figures = by_day_rows.get(
            d.isoformat(), {"total": ZERO, "cash": ZERO, "upi": ZERO, "receipts": 0}
        )
        by_day.append({"date": d, **figures})
        d += timedelta(days=1)

    type_rows = db.execute(
        select(
            u.c.kind,
            u.c.particulars,
            money(is_today),
            money(),
            receipts(),
        ).group_by(u.c.kind, u.c.particulars)
    ).all()
    fee_labels = {
        c["code"]: c["label"]
        for c in _fee_type_columns(db, {p for k, p, *_ in type_rows if k == "fee"})
    }
    by_type = sorted(
        (
            {
                "kind": kind,
                "label": fee_labels.get(particulars, fee_type_label(particulars))
                if kind == "fee"
                else particulars,
                "today": today_amt,
                "week": week_amt,
                "receipts": n,
            }
            for kind, particulars, today_amt, week_amt, n in type_rows
        ),
        key=lambda r: (r["kind"] != "fee", -r["week"], r["label"]),
    )

    return {
        "today": as_period(row[:6]),
        "week": as_period(row[6:]),
        "by_day": by_day,
        "by_type": by_type,
        "today_date": now.date(),
        "week_start": week_start.date(),
    }


def collections_summary(
    db: Session,
    *,
    group_by: str,  # "day" | "month" | "semester" | "year" | "batch"
    date_from: date | None = None,
    date_to: date | None = None,
    mode: str | None = None,
) -> dict:
    """The at-a-glance Collections page, aggregated in SQL.

    `headline` is today/this-month/this-year over the UNFILTERED books — "what
    did we take today" must not move because someone filtered the buckets.
    `buckets` groups the filtered set by the chosen dimension. Both used to be
    computed in the browser from the full day-book, which pagination ended.
    """
    now = datetime.now(UTC)
    today_start = datetime.combine(now.date(), time.min, tzinfo=UTC)
    month_start = today_start.replace(day=1)
    year_start = month_start.replace(month=1)

    all_u = _collections_union()  # unfiltered — never None (both kinds present)
    (
        today_total,
        today_cash,
        today_upi,
        month_total,
        year_total,
    ) = db.execute(
        select(
            func.coalesce(func.sum(case((all_u.c.paid_on >= today_start, all_u.c.amount), else_=0)), 0),
            func.coalesce(
                func.sum(
                    case(
                        (
                            (all_u.c.paid_on >= today_start) & (all_u.c.mode == "cash"),
                            all_u.c.amount,
                        ),
                        else_=0,
                    )
                ),
                0,
            ),
            func.coalesce(
                func.sum(
                    case(
                        (
                            (all_u.c.paid_on >= today_start) & (all_u.c.mode == "upi"),
                            all_u.c.amount,
                        ),
                        else_=0,
                    )
                ),
                0,
            ),
            func.coalesce(func.sum(case((all_u.c.paid_on >= month_start, all_u.c.amount), else_=0)), 0),
            func.coalesce(func.sum(case((all_u.c.paid_on >= year_start, all_u.c.amount), else_=0)), 0),
        )
    ).one()

    u = _collections_union(date_from=date_from, date_to=date_to, mode=mode)

    # The grouping key, its display label and its sort string — all in SQL, so
    # the page just renders. Time buckets use UTC dates, matching the old
    # client-side bucketing over ISO timestamps.
    if group_by == "day":
        key = func.to_char(u.c.paid_on, "YYYY-MM-DD")
        label, sort = key, key
    elif group_by == "month":
        key = func.to_char(u.c.paid_on, "YYYY-MM")
        label, sort = key, key
    elif group_by == "year":
        key = func.to_char(u.c.paid_on, "YYYY")
        label, sort = key, key
    elif group_by == "semester":
        # Misc receipts and one-time fees aren't tied to a semester. NULL is
        # tested explicitly — Postgres concat() ignores NULLs, so a coalesce
        # around it would never fire.
        no_sem = u.c.semester_number.is_(None)
        key = case((no_sem, "none"), else_=func.concat("s", u.c.semester_number))
        label = case(
            (no_sem, "Not semester-linked"),
            else_=func.concat("Semester ", u.c.semester_number),
        )
        sort = case(
            (no_sem, "zzz"),
            else_=func.lpad(func.cast(u.c.semester_number, String), 2, "0"),
        )
    elif group_by == "batch":
        key = u.c.batch_id
        label = func.concat(u.c.course, " · ", u.c.batch_name)
        sort = func.concat(func.cast(u.c.batch_start_year, String), "-", u.c.batch_name)
    else:
        raise ApiError(f"Unknown group_by: {group_by}")

    buckets = [
        {
            "key": k,
            "label": lbl,
            "sort": srt,
            "receipts": receipts,
            "cash": cash,
            "upi": upi,
            "total": total,
        }
        for k, lbl, srt, receipts, cash, upi, total in db.execute(
            select(
                key.label("key"),
                label.label("label"),
                sort.label("sort"),
                func.count(func.distinct(u.c.receipt_no)),
                func.coalesce(func.sum(case((u.c.mode == "cash", u.c.amount), else_=0)), 0),
                func.coalesce(func.sum(case((u.c.mode == "upi", u.c.amount), else_=0)), 0),
                func.coalesce(func.sum(u.c.amount), 0),
            ).group_by(key, label, sort)
        ).all()
    ]

    # Misc collections broken down by their defined type — the same date/mode
    # filters as the buckets, always active receipts only. Legacy rows without
    # a type fall back to their fee_label snapshot, so nothing is lumped into
    # an "other" bucket.
    misc_label = func.coalesce(MiscFeeType.label, MiscReceipt.fee_label)
    misc_q = (
        select(
            misc_label.label("label"),
            func.count(func.distinct(MiscReceipt.receipt_no)),
            func.coalesce(
                func.sum(case((MiscReceipt.mode == "cash", MiscReceipt.amount), else_=0)), 0
            ),
            func.coalesce(
                func.sum(case((MiscReceipt.mode == "upi", MiscReceipt.amount), else_=0)), 0
            ),
            func.coalesce(func.sum(MiscReceipt.amount), 0),
        )
        .select_from(MiscReceipt)
        .outerjoin(MiscFeeType, MiscFeeType.code == MiscReceipt.misc_fee_type_code)
        .where(MiscReceipt.status == "active")
        .group_by(misc_label)
        .order_by(func.coalesce(func.sum(MiscReceipt.amount), 0).desc())
    )
    if date_from:
        misc_q = misc_q.where(
            MiscReceipt.paid_on >= datetime.combine(date_from, time.min, tzinfo=UTC)
        )
    if date_to:
        misc_q = misc_q.where(
            MiscReceipt.paid_on
            < datetime.combine(date_to + timedelta(days=1), time.min, tzinfo=UTC)
        )
    if mode:
        misc_q = misc_q.where(MiscReceipt.mode == mode)

    by_misc_type = [
        {
            "key": lbl,
            "label": lbl,
            "sort": lbl,
            "receipts": receipts,
            "cash": cash,
            "upi": upi,
            "total": total,
        }
        for lbl, receipts, cash, upi, total in db.execute(misc_q).all()
    ]

    return {
        "headline": {
            "today_total": today_total,
            "today_cash": today_cash,
            "today_upi": today_upi,
            "month_total": month_total,
            "year_total": year_total,
        },
        "buckets": buckets,
        "by_misc_type": by_misc_type,
    }


def pending_fees(db: Session, student_id: str) -> dict:
    row = db.execute(_student_context().where(Student.id == student_id)).one_or_none()
    if row is None:
        raise ApiError("Student not found.", status_code=404)
    student, batch, course, _dept = row

    lines = [l for l in _ledger_rows(db, student_id) if l["balance"] > ZERO]

    def shape(l: dict) -> dict:
        return {
            "ledger_id": l["id"],
            "fee_type": l["fee_type"],
            "label": l["label"],
            "misc_assignment_id": l["misc_assignment_id"],
            "semester_number": l["semester_number"],
            "amount_due": l["amount_due"],
            "amount_paid": l["amount_paid"],
            "balance": l["balance"],
            "payment_status": l["payment_status"],
        }

    return {
        "student_id": student.id,
        "student_name": student.name,
        "student_ref": student.roll_no or student.application_no,
        "course": course.name,
        "batch_name": batch.batch_name,
        "total_outstanding": sum((l["balance"] for l in lines), ZERO),
        # Fee receipts settle fee lines; misc dues go through a misc receipt.
        "lines": [shape(l) for l in lines if l["misc_assignment_id"] is None],
        "misc_lines": [shape(l) for l in lines if l["misc_assignment_id"] is not None],
    }


def fee_preview(db: Session, batch_id: str) -> dict:
    """What the admissions form shows: the admission fee is payable now; the
    semester-1 ladder only accrues once the admission is confirmed."""
    batch = db.get(AcademicBatch, batch_id)
    if batch is None:
        raise ApiError("Unknown batch.", status_code=404)

    admission = resolve_fee_structure(db, batch.course_id, batch.id, None, "admission")
    due_now = (
        [{"fee_type": "admission", "semester_number": 1, "amount": admission.amount}]
        if admission
        else []
    )

    sem1 = [
        {"fee_type": f.fee_type, "semester_number": 1, "amount": f.amount}
        for f in fee_lines_for_semester(db, batch.course_id, batch.id, 1)
        if f.fee_type != "dropout_processing"
    ]
    sem1.sort(key=lambda f: f["fee_type"])

    return {
        "due_now": due_now,
        "on_confirmation": sem1,
        "due_now_total": sum((f["amount"] for f in due_now), ZERO),
        "on_confirmation_total": sum((f["amount"] for f in sem1), ZERO),
    }


# --------------------------------------------------------------------------
# Progress (the owner's overview — the old /dashboard endpoint is gone)
# --------------------------------------------------------------------------

def progress(db: Session) -> dict:
    # One status group-by covers the headline counts AND the by-status chart.
    student_status_rows = db.execute(
        select(Student.status, func.count()).group_by(Student.status)
    ).all()
    by_status_count = dict(student_status_rows)
    total_students = sum(by_status_count.values())
    active_students = by_status_count.get("active", 0)

    charged: Decimal
    collected: Decimal
    charged, collected = db.execute(
        select(
            func.coalesce(func.sum(VFeeStatus.amount_due), 0),
            func.coalesce(func.sum(VFeeStatus.amount_paid), 0),
        )
    ).one()

    rate = float(collected / charged * 100) if charged > ZERO else 0.0

    # Outstanding with the dropout leg excluded — the card that answers "what
    # is still collectible from students who are actually here".
    nd_charged, nd_collected = db.execute(
        select(
            func.coalesce(func.sum(VFeeStatus.amount_due), 0),
            func.coalesce(func.sum(VFeeStatus.amount_paid), 0),
        )
        .join(Student, VFeeStatus.student_id == Student.id)
        .where(Student.status.not_in(DROPOUT_STATUSES))
    ).one()

    dept_rows = db.execute(
        select(
            Department.name,
            func.coalesce(func.sum(VFeeStatus.amount_due), 0),
            func.coalesce(func.sum(VFeeStatus.amount_paid), 0),
        )
        .join(Course, Course.dept_id == Department.id)
        .join(AcademicBatch, AcademicBatch.course_id == Course.id)
        .join(Student, Student.batch_id == AcademicBatch.id)
        .join(VFeeStatus, VFeeStatus.student_id == Student.id)
        .group_by(Department.name)
    ).all()
    by_department = [
        {"department": name, "collected": paid, "outstanding": due - paid}
        for name, due, paid in dept_rows
    ]

    by_student_status = [{"name": s, "value": c} for s, c in student_status_rows]

    return {
        "total_students": total_students,
        "active_students": active_students,
        "total_collected": collected,
        "outstanding_dues": charged - collected,
        "outstanding_excl_dropouts": nd_charged - nd_collected,
        "collection_rate": round(rate, 1),
        "monthly_collections": _collections_by_month(db),
        "fee_status_split": _fee_status_split(db),
        "by_department": by_department,
        "by_student_status": by_student_status,
        "payment_mode_split": _payment_mode_split(db),
    }


def _fee_status_split(db: Session) -> list[dict]:
    """Ledger-line counts by paid/partial/unpaid, in a fixed display order."""
    status_counts = dict(
        db.execute(
            select(VFeeStatus.payment_status, func.count()).group_by(VFeeStatus.payment_status)
        ).all()
    )
    return [
        {"name": name, "value": status_counts.get(name, 0)}
        for name in ("unpaid", "partial", "paid")
    ]


def _payment_mode_split(db: Session) -> list[dict]:
    """All-time collections by payment channel — fee AND misc receipts, unlike
    `monthly_collections`, since this answers "how are we being paid", not
    "what's charged against the fee ladder"."""
    u = _collections_union()  # unfiltered — never None (both kinds present)
    totals = dict(db.execute(select(u.c.mode, func.coalesce(func.sum(u.c.amount), 0)).group_by(u.c.mode)).all())
    return [{"mode": m, "amount": totals.get(m, ZERO)} for m in ("cash", "upi")]


MONTH_ABBR = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _collections_by_month(db: Session, months: int = 12) -> list[dict]:
    """Active fee collections bucketed by calendar month, oldest first. Empty
    months still appear — a gap in the trend line is information."""
    now = datetime.now(UTC)

    buckets: list[dict] = []
    index: dict[tuple[int, int], int] = {}
    year, month = now.year, now.month
    for i in range(months - 1, -1, -1):
        m = month - i
        y = year
        while m <= 0:
            m += 12
            y -= 1
        index[(y, m)] = len(buckets)
        buckets.append({"month": f"{MONTH_ABBR[m - 1]} {str(y)[2:]}", "amount": ZERO})

    rows = db.execute(
        select(
            func.extract("year", FeeReceipt.paid_on),
            func.extract("month", FeeReceipt.paid_on),
            func.sum(FeeReceipt.amount_paid),
        )
        .where(FeeReceipt.status == "active")
        .group_by(
            func.extract("year", FeeReceipt.paid_on),
            func.extract("month", FeeReceipt.paid_on),
        )
    ).all()

    for y, m, amount in rows:
        i = index.get((int(y), int(m)))
        if i is not None:
            buckets[i]["amount"] = amount

    return buckets


# --------------------------------------------------------------------------
# Audit log
# --------------------------------------------------------------------------

def audit_log(
    db: Session,
    pp: PageParams,
    *,
    action: str | None = None,
    actor_id: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    search: str | None = None,
) -> dict:
    stmt = (
        select(AuditLog, User.name, Student)
        .outerjoin(User, AuditLog.actor_id == User.id)
        .outerjoin(Student, AuditLog.student_id == Student.id)
        .order_by(AuditLog.at.desc())
    )

    if action:
        stmt = stmt.where(AuditLog.action == action)
    if actor_id:
        stmt = stmt.where(AuditLog.actor_id == actor_id)
    if date_from:
        stmt = stmt.where(func.date(AuditLog.at) >= date_from)
    if date_to:
        stmt = stmt.where(func.date(AuditLog.at) <= date_to)
    if search:
        like = f"%{search.strip()}%"
        stmt = stmt.where(
            or_(
                AuditLog.detail.ilike(like),
                AuditLog.ref.ilike(like),  # a receipt number / ledger id
                Student.name.ilike(like),
                Student.roll_no.ilike(like),
                Student.application_no.ilike(like),
            )
        )

    total = _count(db, stmt)
    items = [
        {
            "id": a.id,
            "action": a.action,
            "student_id": a.student_id,
            "student_name": student.name if student else None,
            "student_ref": (student.roll_no or student.application_no) if student else None,
            "actor_id": a.actor_id,
            "actor_name": actor_name or "—",
            "at": a.at,
            "detail": a.detail,
            "amount": a.amount,
            "ref": a.ref,
        }
        for a, actor_name, student in db.execute(
            stmt.offset(pp.offset).limit(pp.page_size)
        ).all()
    ]
    return page_of(items, total, pp)
