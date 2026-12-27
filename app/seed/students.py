"""The 5,000-student scenario matrix.

Every state change goes through `app/services/*` exactly as the routers use
them — admit, confirm, promote, graduate, drop out, pay, cancel, readmit —
so the demo dataset can never drift from what the real application would
produce: same audit trail, same view-derived balances, same sequence-minted
numbers.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from itertools import count
from decimal import Decimal
from random import Random

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AcademicBatch, Course, FeeLedger, Teacher
from app.seed.masters import SeedMasters, final_semester
from app.seed.names import (
    MISC_LABELS,
    REASONS_CANCEL,
    REASONS_DROPOUT,
    REASONS_READMIT,
    address,
    aadhaar_sequence,
    full_name,
    guardian_name,
    phone,
)
from app.services import lifecycle, payments
from app.services.fees import ZERO, ledger_state

PAYEE_LABELS = ("Father", "Mother", "Guardian")
_UTR = count(1)  # demo UPI references must be unique, so they are counted, not drawn


def _utr() -> str:
    return f"4{next(_UTR):011d}"

# How the ~27-28 seats in a batch split across scenarios, by whether the
# batch's course would realistically have finished by "today" already.
WEIGHTS_YOUNG = {
    "provisional_unconfirmed": 2,
    "admission_cancelled_unpaid": 1,
    "admission_cancelled_paid": 1,
    "active": 18,
    "graduated_paid": 0,
    "graduated_dues": 0,
    "dropout_pending": 1,
    "dropout_cleared": 2,
    "dropout_readmitted": 1,
}
WEIGHTS_MATURE = {
    "provisional_unconfirmed": 1,
    "admission_cancelled_unpaid": 1,
    "admission_cancelled_paid": 1,
    "active": 6,
    "graduated_paid": 8,
    "graduated_dues": 4,
    "dropout_pending": 1,
    "dropout_cleared": 3,
    "dropout_readmitted": 1,
}


def _allocate(count: int, weights: dict[str, int]) -> dict[str, int]:
    """Largest-remainder apportionment of `count` seats across `weights`."""
    total_weight = sum(weights.values())
    raw = {k: count * w / total_weight for k, w in weights.items()}
    floors = {k: int(v) for k, v in raw.items()}
    remainder = count - sum(floors.values())
    order = sorted(raw, key=lambda k: raw[k] - floors[k], reverse=True)
    for k in order[:remainder]:
        floors[k] += 1
    return floors


def counts_per_batch(total: int, n_batches: int) -> list[int]:
    base, remainder = divmod(total, n_batches)
    return [base + 1 if i < remainder else base for i in range(n_batches)]


def _sample_fraction(rng: Random) -> Decimal:
    r = rng.random()
    if r < 0.40:
        return Decimal("1.0")
    if r < 0.75:
        return Decimal("0.5")
    return ZERO


def _open_ledgers(db: Session, student_id: str) -> list[tuple[FeeLedger, Decimal]]:
    rows = db.execute(select(FeeLedger).where(FeeLedger.student_id == student_id)).scalars().all()
    out = []
    for ledger in rows:
        state = ledger_state(db, ledger.id)
        balance = state.balance if state else ledger.amount_due
        if balance > ZERO:
            out.append((ledger, balance))
    return out


def _pay_balance(
    db: Session,
    student_id: str,
    actor_id: str,
    rng: Random,
    *,
    fraction: Decimal,
    with_concession: bool = False,
) -> str | None:
    """Settle `fraction` of every open ledger line in one receipt — the same
    multi-line-receipt path a cashier uses when a student clears several fee
    lines at once."""
    open_lines = _open_ledgers(db, student_id)
    if not open_lines:
        return None

    mode = "cash" if rng.random() < 0.6 else "upi"
    upi_txn_time = datetime.now(UTC) if mode == "upi" else None
    upi_payee_name = rng.choice(PAYEE_LABELS) if mode == "upi" else None

    lines: list[dict] = []
    concession_applied = False
    for ledger, balance in open_lines:
        concession = ZERO
        if with_concession and not concession_applied and balance > Decimal("100"):
            concession = (balance * Decimal("0.05")).quantize(Decimal("0.01"))
            concession_applied = True
        amount = ((balance - concession) * fraction).quantize(Decimal("0.01"))
        if amount <= ZERO:
            continue
        lines.append({"ledger_id": ledger.id, "amount_paid": amount, "concession": concession})

    if not lines:
        return None
    return payments.record_payment(
        db, lines, mode, actor_id, upi_txn_time, upi_payee_name,
        _utr() if mode == "upi" else None,
    )


def _maybe_misc_receipt(db: Session, student_id: str, actor_id: str, rng: Random, prob: float = 0.10) -> None:
    if rng.random() >= prob:
        return
    label, base = rng.choice(MISC_LABELS)
    mode = "cash" if rng.random() < 0.6 else "upi"
    upi_txn_time = datetime.now(UTC) if mode == "upi" else None
    upi_payee_name = rng.choice(PAYEE_LABELS) if mode == "upi" else None
    concession = ZERO
    if rng.random() < 0.2:
        concession = (Decimal(base) * Decimal("0.1")).quantize(Decimal("0.01"))
    payments.create_misc_receipt(
        db, student_id, label, Decimal(base) - concession, mode, actor_id,
        concession, upi_txn_time, upi_payee_name,
        _utr() if mode == "upi" else None,
    )


def _dropout(db: Session, student_id: str, actor_id: str, rng: Random, waive_prob: float) -> None:
    open_before = _open_ledgers(db, student_id)
    waivers = [{"ledger_id": ledger.id, "waive": True} for ledger, _ in open_before if rng.random() < waive_prob]
    lifecycle.initiate_dropout(db, student_id, rng.choice(REASONS_DROPOUT), waivers, actor_id)


def _admit(
    db: Session, batch: AcademicBatch, teacher_id: str, aadhaar_iter, rng: Random, admitted_on: date,
):
    name, gender = full_name(rng)
    last_name = name.split()[-1]
    birth_year = admitted_on.year - rng.randint(17, 20)
    data = {
        "batch_id": batch.id,
        "name": name,
        "admitted_on": admitted_on,
        "phone": phone(rng),
        "email": None,
        "date_of_birth": date(birth_year, rng.randint(1, 12), rng.randint(1, 28)),
        "gender": gender,
        "address": address(rng),
        "guardian_name": guardian_name(rng, last_name),
        "guardian_phone": phone(rng),
        "aadhaar_no": next(aadhaar_iter),
        "ref_teacher_id": teacher_id,
    }
    return lifecycle.admit_student(db, data)


@dataclass
class BatchStats:
    students: int = 0


def seed_batch(
    db: Session,
    course: Course,
    batch: AcademicBatch,
    next_batch: AcademicBatch | None,
    teachers: list[Teacher],
    total: int,
    aadhaar_iter,
    rng: Random,
    actor_id: str,
) -> int:
    """Populate one course/batch with its share of the scenario matrix.
    Returns the number of students created."""
    final_sem = final_semester(course)
    today = date.today()
    elapsed_years = max(0, today.year - batch.start_year)
    elapsed_sem = elapsed_years * 2
    mature = elapsed_sem >= final_sem
    ceiling = min(final_sem, max(1, elapsed_sem + 1))

    weights = WEIGHTS_MATURE if mature else WEIGHTS_YOUNG
    alloc = _allocate(max(0, total - 2), weights)

    admitted_on = date(batch.start_year, 6, rng.randint(1, 15))

    def pick_teacher() -> str:
        return rng.choice(teachers).id

    bulk_specs: list[dict] = []
    for _ in range(alloc["active"]):
        target = rng.randint(1, max(1, final_sem - 2)) if mature else rng.randint(1, ceiling)
        bulk_specs.append({"kind": "active", "promote_to": target})
    for _ in range(alloc["graduated_paid"]):
        bulk_specs.append({"kind": "graduated_paid", "promote_to": final_sem})
    for _ in range(alloc["graduated_dues"]):
        bulk_specs.append({"kind": "graduated_dues", "promote_to": final_sem})
    for _ in range(alloc["dropout_pending"]):
        bulk_specs.append({"kind": "dropout_pending", "promote_to": rng.randint(1, min(3, final_sem))})
    for _ in range(alloc["dropout_cleared"]):
        bulk_specs.append({"kind": "dropout_cleared", "promote_to": rng.randint(1, min(3, final_sem))})
    for _ in range(alloc["dropout_readmitted"]):
        bulk_specs.append({"kind": "dropout_readmitted", "promote_to": rng.randint(1, min(3, final_sem))})

    # --- admit + confirm the whole bulk pool, then roll them (first run,
    # alphabetical) before anything is promoted, paid or dropped ---
    bulk_students = []
    for spec in bulk_specs:
        student = _admit(db, batch, pick_teacher(), aadhaar_iter, rng, admitted_on)
        lifecycle.confirm_admission(db, student.id)
        bulk_students.append((student, spec))
    db.flush()
    if bulk_students:
        lifecycle.generate_roll_numbers(db, batch.id, actor_id)

    max_target = max((s["promote_to"] for _, s in bulk_students), default=1)
    for wave_sem in range(2, max_target + 1):
        ids = [st.id for st, spec in bulk_students if spec["promote_to"] >= wave_sem]
        if ids:
            lifecycle.promote_students(db, ids, actor_id)

    for student, spec in bulk_students:
        kind = spec["kind"]
        if kind == "active":
            fraction = _sample_fraction(rng)
            receipt_no = None
            if fraction > ZERO:
                receipt_no = _pay_balance(
                    db, student.id, actor_id, rng, fraction=fraction, with_concession=rng.random() < 0.05
                )
            _maybe_misc_receipt(db, student.id, actor_id, rng)
            if receipt_no and rng.random() < 0.02:
                payments.cancel_fee_receipt(db, receipt_no, "Entered in error — reissuing", actor_id)
        elif kind == "graduated_paid":
            _pay_balance(db, student.id, actor_id, rng, fraction=Decimal("1.0"))
            lifecycle.graduate_students(db, [student.id], actor_id)
        elif kind == "graduated_dues":
            _pay_balance(db, student.id, actor_id, rng, fraction=Decimal("0.4"))
            lifecycle.graduate_students(db, [student.id], actor_id)
        elif kind == "dropout_pending":
            _dropout(db, student.id, actor_id, rng, waive_prob=0.3)
        elif kind == "dropout_cleared":
            _dropout(db, student.id, actor_id, rng, waive_prob=0.5)
            _pay_balance(db, student.id, actor_id, rng, fraction=Decimal("1.0"))
        elif kind == "dropout_readmitted":
            _dropout(db, student.id, actor_id, rng, waive_prob=0.5)
            _pay_balance(db, student.id, actor_id, rng, fraction=Decimal("1.0"))
            target_batch = next_batch if next_batch is not None else batch
            lifecycle.readmit_student(
                db, student.id, target_batch.id, 1, rng.choice(REASONS_READMIT), actor_id
            )

    # --- a student admitted, confirmed and rolled *after* the first pass —
    # exercises the admission-order (not alphabetical) roll assignment ---
    after_roll = _admit(db, batch, pick_teacher(), aadhaar_iter, rng, admitted_on)
    lifecycle.confirm_admission(db, after_roll.id)
    db.flush()
    lifecycle.generate_roll_numbers(db, batch.id, actor_id)
    _pay_balance(db, after_roll.id, actor_id, rng, fraction=_sample_fraction(rng))

    # --- confirmed but never rolled — no further roll-number run touches
    # this batch after this student joins it ---
    no_roll = _admit(db, batch, pick_teacher(), aadhaar_iter, rng, admitted_on)
    lifecycle.confirm_admission(db, no_roll.id)
    _pay_balance(db, no_roll.id, actor_id, rng, fraction=_sample_fraction(rng))

    for _ in range(alloc["provisional_unconfirmed"]):
        student = _admit(db, batch, pick_teacher(), aadhaar_iter, rng, admitted_on)
        if rng.random() < 0.5:
            _pay_balance(db, student.id, actor_id, rng, fraction=Decimal("0.5"))

    for _ in range(alloc["admission_cancelled_unpaid"]):
        student = _admit(db, batch, pick_teacher(), aadhaar_iter, rng, admitted_on)
        lifecycle.cancel_admission(db, student.id, rng.choice(REASONS_CANCEL), actor_id)

    for _ in range(alloc["admission_cancelled_paid"]):
        student = _admit(db, batch, pick_teacher(), aadhaar_iter, rng, admitted_on)
        _pay_balance(db, student.id, actor_id, rng, fraction=Decimal("1.0"))
        lifecycle.cancel_admission(db, student.id, rng.choice(REASONS_CANCEL), actor_id)

    return len(bulk_students) + 2 + sum(
        alloc[k] for k in ("provisional_unconfirmed", "admission_cancelled_unpaid", "admission_cancelled_paid")
    )


def seed_students(
    db: Session,
    masters: SeedMasters,
    rng: Random,
    actor_id: str,
    total: int,
    commit_every: int,
    on_progress: Callable[[int, str], None] | None = None,
) -> int:
    dept_code_by_id = {dept.id: code for code, dept in masters.departments.items()}

    batch_rows: list[tuple[Course, AcademicBatch, AcademicBatch | None]] = []
    for course in masters.courses.values():
        by_year = masters.batches_by_course[course.id]
        years = sorted(by_year)
        for i, year in enumerate(years):
            next_batch = by_year[years[i + 1]] if i + 1 < len(years) else None
            batch_rows.append((course, by_year[year], next_batch))

    counts = counts_per_batch(total, len(batch_rows))
    aadhaar_iter = aadhaar_sequence()

    seeded = 0
    since_commit = 0
    for i, ((course, batch, next_batch), count) in enumerate(zip(batch_rows, counts, strict=True)):
        dept_code = dept_code_by_id[course.dept_id]
        teachers = masters.teachers_by_dept[dept_code]
        batch_rng = Random(rng.getrandbits(63))

        created = seed_batch(
            db, course, batch, next_batch, teachers, count, aadhaar_iter, batch_rng, actor_id
        )
        seeded += created
        since_commit += created

        if since_commit >= commit_every:
            db.commit()
            since_commit = 0

        if on_progress:
            on_progress(seeded, f"{course.code} {batch.batch_name}")

    db.commit()
    return seeded
