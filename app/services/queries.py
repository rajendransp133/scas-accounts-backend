"""Read models. Everything the pages render, joined and derived server-side.

This is the port of the query half of the frontend's `lib/fees.ts` — the shapes
returned here match `FeeStatusRow`, `CollectionRow` and `GroupedReceipt` exactly,
so the pages keep their columns, filters and CSV exports unchanged.
"""

from collections import defaultdict
from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import Select, func, or_, select
from sqlalchemy.orm import Session

from app.core.errors import ApiError
from app.models import (
    AcademicBatch,
    AuditLog,
    Course,
    Department,
    FeeLedger,
    FeeReceipt,
    FeeStructure,
    MiscReceipt,
    Student,
    StudentStatusHistory,
    User,
)
from app.models.views import VFeeStatus
from app.services.audit import fee_type_label
from app.services.fees import ZERO, fee_lines_for_semester, final_semester, resolve_fee_structure

# roll number once confirmed, else the application number
STUDENT_REF = func.coalesce(Student.roll_no, Student.application_no)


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
    *,
    search: str | None = None,
    dept_id: str | None = None,
    course_id: str | None = None,
    batch_id: str | None = None,
    status: str | None = None,
) -> list[dict]:
    stmt = _student_context()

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

    stmt = stmt.order_by(Student.name)
    rows = db.execute(stmt).all()

    # One grouped pass over the view instead of a balance query per student.
    balances = dict(
        db.execute(
            select(VFeeStatus.student_id, func.sum(VFeeStatus.balance)).group_by(
                VFeeStatus.student_id
            )
        ).all()
    )

    out = []
    for student, batch, course, dept in rows:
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
            }
        )
    return out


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
    # Misc receipts are their own total — folding them into total_paid would make
    # a student's Paid exceed their Due.
    misc_collected = sum((m.amount for m in misc if m.status == "active"), ZERO)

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

    return {
        "student": _student_dict(student),
        "student_ref": student.roll_no or student.application_no,
        "department": dept.name,
        "dept_id": dept.id,
        "course": course.name,
        "course_id": course.id,
        "batch_name": batch.batch_name,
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
        "amount": m.amount,
        "concession": m.concession,
        "receipt_no": m.receipt_no,
        "paid_on": m.paid_on,
        "mode": m.mode,
        "status": m.status,
        "cancelled_reason": m.cancelled_reason,
        "cancelled_by": m.cancelled_by,
    }


def _ledger_rows(db: Session, student_id: str) -> list[dict]:
    """A student's ledger lines with their derived state, from the view."""
    rows = db.execute(
        select(FeeLedger, VFeeStatus)
        .join(VFeeStatus, VFeeStatus.ledger_id == FeeLedger.id)
        .where(FeeLedger.student_id == student_id)
        # One-time fees (semester NULL) sort last, as they do in the UI today.
        .order_by(func.coalesce(FeeLedger.semester_number, 99), FeeLedger.fee_type)
    ).all()

    return [
        {
            "id": l.id,
            "student_id": l.student_id,
            "fee_structure_id": l.fee_structure_id,
            "fee_type": l.fee_type,
            "semester_number": l.semester_number,
            "amount_due": l.amount_due,
            "due_date": l.due_date,
            "amount_paid": v.amount_paid,
            "balance": v.balance,
            "payment_status": v.payment_status,
        }
        for l, v in rows
    ]


# --------------------------------------------------------------------------
# Receipts
# --------------------------------------------------------------------------

def _grouped_receipts(
    db: Session,
    *,
    student_id: str | None = None,
    search: str | None = None,
    limit: int | None = None,
    active_only: bool = False,
) -> list[dict]:
    """Collapse fee-receipt rows into one entry per receipt number, newest first.

    `active_only` is for the dashboard's "recent collections" list: a cancelled
    receipt is money the college did *not* take, so listing it there would
    contradict the collected total right above it (which counts active rows only).
    The receipts *page* still shows cancelled ones — that is the audit view.
    """
    stmt = (
        select(FeeReceipt, FeeLedger, Student, AcademicBatch, Course)
        .join(FeeLedger, FeeReceipt.ledger_id == FeeLedger.id)
        .join(Student, FeeLedger.student_id == Student.id)
        .join(AcademicBatch, Student.batch_id == AcademicBatch.id)
        .join(Course, AcademicBatch.course_id == Course.id)
    )
    if active_only:
        stmt = stmt.where(FeeReceipt.status == "active")
    if student_id:
        stmt = stmt.where(Student.id == student_id)
    if search:
        like = f"%{search.strip()}%"
        stmt = stmt.where(
            or_(
                FeeReceipt.receipt_no.ilike(like),
                Student.name.ilike(like),
                Student.roll_no.ilike(like),
                Student.application_no.ilike(like),
            )
        )
    stmt = stmt.order_by(FeeReceipt.paid_on.desc())

    groups: dict[str, dict] = {}
    for receipt, ledger, student, batch, course in db.execute(stmt).all():
        group = groups.get(receipt.receipt_no)
        if group is None:
            group = {
                "receipt_no": receipt.receipt_no,
                "paid_on": receipt.paid_on,
                "mode": receipt.mode,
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
                "semester_number": ledger.semester_number,
                "amount_paid": receipt.amount_paid,
            }
        )

    out = sorted(groups.values(), key=lambda g: g["paid_on"], reverse=True)
    return out[:limit] if limit else out


def list_receipts(db: Session, search: str | None = None) -> list[dict]:
    return _grouped_receipts(db, search=search)


def receipt_document(db: Session, receipt_no: str) -> dict:
    """Exactly the props `components/pdf/receiptDocs.tsx` takes — so the PDF layer
    needs no changes at all."""
    groups = _grouped_receipts(db, search=None)
    for g in groups:
        if g["receipt_no"] == receipt_no:
            return {
                "receiptNo": g["receipt_no"],
                "date": g["paid_on"].isoformat(),
                "studentName": g["student_name"],
                "rollNo": g["student_ref"],
                "course": g["course"],
                "batch": g["batch_name"],
                "mode": g["mode"],
                "lines": [
                    {
                        "fee_type": line["fee_type"],
                        "semester_number": line["semester_number"],
                        "amount": line["amount_paid"],
                    }
                    for line in g["lines"]
                ],
                "total": g["total"],
                "cancelled": g["status"] == "cancelled",
            }
    raise ApiError(f"Receipt {receipt_no} not found.", status_code=404)


def list_misc_receipts(db: Session, search: str | None = None) -> list[dict]:
    stmt = (
        select(MiscReceipt, Student)
        .join(Student, MiscReceipt.student_id == Student.id)
        .order_by(MiscReceipt.paid_on.desc())
    )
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

    return [
        {
            **_misc_dict(m),
            "student_name": s.name,
            "student_ref": s.roll_no or s.application_no,
        }
        for m, s in db.execute(stmt).all()
    ]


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
    return {
        **_misc_dict(receipt),
        "student_name": student.name,
        "student_ref": student.roll_no or student.application_no,
    }


# --------------------------------------------------------------------------
# Reports
# --------------------------------------------------------------------------

def fee_status(
    db: Session,
    *,
    student_id: str | None = None,
    dept_id: str | None = None,
    course_id: str | None = None,
    batch_id: str | None = None,
    semester: int | None = None,
    payment_status: str | None = None,
    student_status: str | None = None,
) -> dict:
    """The reporting view: one row per student ledger line.

    Deliberately NOT filtered to active students by default — a dropout or a
    graduate who left owing money must still surface in the outstanding report.
    """
    stmt = (
        select(FeeLedger, VFeeStatus, Student, AcademicBatch, Course, Department)
        .join(VFeeStatus, VFeeStatus.ledger_id == FeeLedger.id)
        .join(Student, FeeLedger.student_id == Student.id)
        .join(AcademicBatch, Student.batch_id == AcademicBatch.id)
        .join(Course, AcademicBatch.course_id == Course.id)
        .join(Department, Course.dept_id == Department.id)
    )

    if student_id:
        stmt = stmt.where(Student.id == student_id)
    if dept_id:
        stmt = stmt.where(Department.id == dept_id)
    if course_id:
        stmt = stmt.where(Course.id == course_id)
    if batch_id:
        stmt = stmt.where(AcademicBatch.id == batch_id)
    if semester is not None:
        stmt = stmt.where(FeeLedger.semester_number == semester)
    if payment_status:
        stmt = stmt.where(VFeeStatus.payment_status == payment_status)
    if student_status:
        stmt = stmt.where(Student.status == student_status)

    stmt = stmt.order_by(Student.name, FeeLedger.semester_number, FeeLedger.fee_type)

    rows = []
    for ledger, v, student, batch, course, dept in db.execute(stmt).all():
        rows.append(
            {
                "student_id": student.id,
                "student_ref": student.roll_no or student.application_no,
                "student_name": student.name,
                "student_status": student.status,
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
                "dept_id": dept.id,
                "course_id": course.id,
                "batch_id": batch.id,
            }
        )

    return {"rows": rows, "summary": _summarize(rows)}


def _summarize(rows: list[dict]) -> dict:
    total_due = sum((r["amount_due"] for r in rows), ZERO)
    total_collected = sum((r["amount_paid"] for r in rows), ZERO)

    by_status = {"unpaid": 0, "partial": 0, "paid": 0}
    by_dept: dict[str, dict] = defaultdict(lambda: {"due": ZERO, "collected": ZERO})

    for r in rows:
        by_status[r["payment_status"]] += 1
        d = by_dept[r["department"]]
        d["due"] += r["amount_due"]
        d["collected"] += r["amount_paid"]

    departments = sorted(
        (
            {
                "department": name,
                "due": v["due"],
                "collected": v["collected"],
                "outstanding": v["due"] - v["collected"],
            }
            for name, v in by_dept.items()
        ),
        key=lambda d: d["outstanding"],
        reverse=True,
    )

    return {
        "totalDue": total_due,
        "totalCollected": total_collected,
        "totalOutstanding": total_due - total_collected,
        "byDepartment": departments,
        "byPaymentStatus": by_status,
    }


def collections(
    db: Session,
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    mode: str | None = None,
    batch_id: str | None = None,
    kind: str | None = None,  # "fee" | "misc"
) -> dict:
    """The day-book: every ACTIVE collection, fee and misc, joined for reporting."""
    rows: list[dict] = []

    if kind != "misc":
        stmt = (
            select(FeeReceipt, FeeLedger, Student, AcademicBatch, Course)
            .join(FeeLedger, FeeReceipt.ledger_id == FeeLedger.id)
            .join(Student, FeeLedger.student_id == Student.id)
            .join(AcademicBatch, Student.batch_id == AcademicBatch.id)
            .join(Course, AcademicBatch.course_id == Course.id)
            .where(FeeReceipt.status == "active")
        )
        for r, ledger, student, batch, course in db.execute(stmt).all():
            rows.append(
                {
                    "id": r.id,
                    "receipt_no": r.receipt_no,
                    "kind": "fee",
                    "paid_on": r.paid_on,
                    "student_id": student.id,
                    "student_name": student.name,
                    "student_ref": student.roll_no or student.application_no,
                    "course": course.name,
                    "batch_id": batch.id,
                    "batch_name": batch.batch_name,
                    "batch_start_year": batch.start_year,
                    "semester_number": ledger.semester_number,
                    "particulars": fee_type_label(ledger.fee_type),
                    "amount": r.amount_paid,
                    "mode": r.mode,
                }
            )

    if kind != "fee":
        stmt = (
            select(MiscReceipt, Student, AcademicBatch, Course)
            .join(Student, MiscReceipt.student_id == Student.id)
            .join(AcademicBatch, Student.batch_id == AcademicBatch.id)
            .join(Course, AcademicBatch.course_id == Course.id)
            .where(MiscReceipt.status == "active")
        )
        for m, student, batch, course in db.execute(stmt).all():
            rows.append(
                {
                    "id": m.id,
                    "receipt_no": m.receipt_no,
                    "kind": "misc",
                    "paid_on": m.paid_on,
                    "student_id": student.id,
                    "student_name": student.name,
                    "student_ref": student.roll_no or student.application_no,
                    "course": course.name,
                    "batch_id": batch.id,
                    "batch_name": batch.batch_name,
                    "batch_start_year": batch.start_year,
                    "semester_number": None,
                    "particulars": m.fee_label,
                    "amount": m.amount,
                    "mode": m.mode,
                }
            )

    # Filters applied uniformly across both kinds, in Python — the two queries are
    # a union of different shapes and the row counts here are day-book sized.
    def keep(r: dict) -> bool:
        on = r["paid_on"].date()
        if date_from and on < date_from:
            return False
        if date_to and on > date_to:
            return False
        if mode and r["mode"] != mode:
            return False
        if batch_id and r["batch_id"] != batch_id:
            return False
        return True

    rows = [r for r in rows if keep(r)]
    rows.sort(key=lambda r: r["paid_on"], reverse=True)

    return {
        "rows": rows,
        "total": sum((r["amount"] for r in rows), ZERO),
        "cash_total": sum((r["amount"] for r in rows if r["mode"] == "cash"), ZERO),
        "upi_total": sum((r["amount"] for r in rows if r["mode"] == "upi"), ZERO),
    }


def pending_fees(db: Session, student_id: str) -> dict:
    row = db.execute(_student_context().where(Student.id == student_id)).one_or_none()
    if row is None:
        raise ApiError("Student not found.", status_code=404)
    student, batch, course, _dept = row

    lines = [l for l in _ledger_rows(db, student_id) if l["balance"] > ZERO]

    return {
        "student_id": student.id,
        "student_name": student.name,
        "student_ref": student.roll_no or student.application_no,
        "course": course.name,
        "batch_name": batch.batch_name,
        "total_outstanding": sum((l["balance"] for l in lines), ZERO),
        "lines": [
            {
                "ledger_id": l["id"],
                "fee_type": l["fee_type"],
                "semester_number": l["semester_number"],
                "amount_due": l["amount_due"],
                "amount_paid": l["amount_paid"],
                "balance": l["balance"],
                "payment_status": l["payment_status"],
            }
            for l in lines
        ],
    }


def fee_preview(db: Session, batch_id: str) -> dict:
    """What the admissions form shows: the admission fee is payable now; the
    semester-1 ladder only accrues once the admission is confirmed."""
    batch = db.get(AcademicBatch, batch_id)
    if batch is None:
        raise ApiError("Unknown batch.", status_code=404)

    admission = resolve_fee_structure(db, batch.course_id, batch.id, None, "admission")
    due_now = (
        [{"fee_type": "admission", "semester_number": None, "amount": admission.amount}]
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
# Dashboard / progress
# --------------------------------------------------------------------------

def dashboard(db: Session) -> dict:
    by_status = dict(
        db.execute(select(Student.status, func.count()).group_by(Student.status)).all()
    )

    charged = db.execute(select(func.coalesce(func.sum(VFeeStatus.amount_due), 0))).scalar_one()
    collected = db.execute(select(func.coalesce(func.sum(VFeeStatus.amount_paid), 0))).scalar_one()

    dropouts_with_dues = db.execute(
        select(func.count(func.distinct(Student.id)))
        .join(VFeeStatus, VFeeStatus.student_id == Student.id)
        .where(
            Student.status.in_(("dropout_initiated", "dropout_pending_dues")),
            VFeeStatus.balance > 0,
        )
    ).scalar_one()

    return {
        "total_students": sum(by_status.values()),
        "active_students": by_status.get("active", 0),
        "provisional_students": by_status.get("provisional", 0),
        "total_collected": collected,
        "outstanding_dues": charged - collected,
        "dropouts_with_dues": dropouts_with_dues,
        # Active only — a cancelled receipt would otherwise be listed as a
        # collection directly beneath a total that excludes it.
        "recent_receipts": _grouped_receipts(db, limit=8, active_only=True),
    }


def progress(db: Session) -> dict:
    total_students = db.execute(select(func.count(Student.id))).scalar_one()
    active_students = db.execute(
        select(func.count(Student.id)).where(Student.status == "active")
    ).scalar_one()

    charged: Decimal = db.execute(
        select(func.coalesce(func.sum(VFeeStatus.amount_due), 0))
    ).scalar_one()
    collected: Decimal = db.execute(
        select(func.coalesce(func.sum(VFeeStatus.amount_paid), 0))
    ).scalar_one()

    rate = float(collected / charged * 100) if charged > ZERO else 0.0

    status_counts = dict(
        db.execute(
            select(VFeeStatus.payment_status, func.count()).group_by(VFeeStatus.payment_status)
        ).all()
    )
    fee_status_split = [
        {"name": name, "value": status_counts.get(name, 0)}
        for name in ("unpaid", "partial", "paid")
    ]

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

    student_status_rows = db.execute(
        select(Student.status, func.count()).group_by(Student.status)
    ).all()
    by_student_status = [{"name": s, "value": c} for s, c in student_status_rows]

    return {
        "total_students": total_students,
        "active_students": active_students,
        "total_collected": collected,
        "outstanding_dues": charged - collected,
        "collection_rate": round(rate, 1),
        "monthly_collections": _collections_by_month(db),
        "fee_status_split": fee_status_split,
        "by_department": by_department,
        "by_student_status": by_student_status,
    }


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
    *,
    action: str | None = None,
    actor_id: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    search: str | None = None,
) -> list[dict]:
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

    return [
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
        for a, actor_name, student in db.execute(stmt).all()
    ]
