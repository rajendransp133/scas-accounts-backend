"""Orchestrates `python -m app.cli seed-demo [--reset] [--students N]`.

Wipes operational data (with `--reset`) and rebuilds a full demo dataset —
6 departments, 30 courses across every level, 6 intake-year batches per
course, and a 5,000-student cohort spanning every lifecycle and payment
scenario the application supports. Every write goes through the same
services the API routers call; nothing here bypasses a business rule.
"""

import time
from random import Random

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.db import SessionLocal
from app.core.ids import uid
from app.core.security import hash_password
from app.models import User
from app.models.enums import DEFAULT_FEE_TYPES
from app.seed.masters import seed_all_masters
from app.seed.students import seed_students

RNG_SEED = 42
TOTAL_STUDENTS_DEFAULT = 5000
COMMIT_EVERY_DEFAULT = 50

# Same truncate list `tests/conftest.py` uses against the test database —
# applied here against the real one, and only when `--reset` is passed.
TABLES = (
    "audit_log", "receipts", "misc_receipts", "ledgers", "misc_fee_assignments",
    "status_history",
    "students", "teachers", "fee_structures", "batches", "courses",
    "departments", "users", "counters", "fee_types",
)

ADMIN_USERNAME = "admin"
ADMIN_PASSWORD = "admin123"
ACCOUNTS_USERS = (("clerk1", "demo123"), ("clerk2", "demo123"))


def _reset(db: Session) -> None:
    print("Wiping existing data...")
    db.execute(text(f"TRUNCATE {', '.join(TABLES)} RESTART IDENTITY CASCADE"))
    for code, label, is_one_time, protected in DEFAULT_FEE_TYPES:
        db.execute(
            text(
                "INSERT INTO fee_types (code, label, is_one_time, protected)"
                " VALUES (:code, :label, :is_one_time, :protected)"
            ),
            {"code": code, "label": label, "is_one_time": is_one_time, "protected": protected},
        )
    db.commit()


def _seed_users(db: Session) -> User:
    admin = User(
        id=uid(),
        username=ADMIN_USERNAME,
        password_hash=hash_password(ADMIN_PASSWORD),
        name="Principal",
        role="admin",
        active=True,
    )
    db.add(admin)
    for username, password in ACCOUNTS_USERS:
        db.add(
            User(
                id=uid(),
                username=username,
                password_hash=hash_password(password),
                name=username.title(),
                role="accounts",
                active=True,
            )
        )
    db.commit()
    accounts_desc = ", ".join(u for u, _ in ACCOUNTS_USERS)
    print(f"Created users: {ADMIN_USERNAME}/{ADMIN_PASSWORD} (admin), {accounts_desc}/demo123 (accounts)")
    return admin


def seed_demo(
    *,
    reset: bool,
    total_students: int = TOTAL_STUDENTS_DEFAULT,
    commit_every: int = COMMIT_EVERY_DEFAULT,
) -> None:
    started = time.monotonic()
    rng = Random(RNG_SEED)

    with SessionLocal() as db:
        if reset:
            _reset(db)
        admin = _seed_users(db)

        print("Seeding masters: departments, courses, batches, teachers, fee structures...")
        masters = seed_all_masters(db, rng)
        db.commit()
        n_batches = sum(len(b) for b in masters.batches_by_course.values())
        n_teachers = sum(len(t) for t in masters.teachers_by_dept.values())
        print(
            f"Masters ready: {len(masters.departments)} departments, {len(masters.courses)} courses, "
            f"{n_batches} batches, {n_teachers} teachers."
        )

        print(f"Seeding {total_students} students across every lifecycle and payment scenario...")

        def on_progress(seeded: int, label: str) -> None:
            if seeded % 250 < commit_every:
                elapsed = time.monotonic() - started
                print(f"  {seeded}/{total_students} students seeded... ({label}, {elapsed:.0f}s elapsed)")

        seeded = seed_students(db, masters, rng, admin.id, total_students, commit_every, on_progress)

    elapsed = time.monotonic() - started
    print(f"Done: seeded {seeded} students in {elapsed:.0f}s.")
