"""Management commands.

    uv run python -m app.cli seed                          # create the initial owner login
    uv run python -m app.cli seed-demo --reset              # wipe + rebuild a 5,000-student demo dataset
    uv run python -m app.cli seed-demo --reset --students N # override the student count (e.g. for a smoke test)

`seed` is minimal by design: one admin account, no demo data. `seed-demo` is
the opposite — every lifecycle and payment scenario the application supports,
built through the real services so it can never drift from what the API
itself would produce.
"""

import sys

from sqlalchemy import select

from app.core.db import SessionLocal
from app.core.ids import uid
from app.core.security import hash_password
from app.models import User

ADMIN_USERNAME = "admin"
ADMIN_PASSWORD = "admin123"


def seed() -> None:
    with SessionLocal() as db:
        existing = db.execute(
            select(User).where(User.username == ADMIN_USERNAME)
        ).scalar_one_or_none()

        if existing is not None:
            print(f"User '{ADMIN_USERNAME}' already exists — nothing to do.")
            return

        db.add(
            User(
                id=uid(),
                username=ADMIN_USERNAME,
                password_hash=hash_password(ADMIN_PASSWORD),
                name="Principal",
                role="admin",
                active=True,
            )
        )
        db.commit()
        print(f"Created owner login: {ADMIN_USERNAME} / {ADMIN_PASSWORD}")
        print("Change this password before going live.")


def seed_demo() -> None:
    from app.seed.demo import TOTAL_STUDENTS_DEFAULT, seed_demo as run_seed_demo

    args = sys.argv[2:]
    reset = "--reset" in args
    total_students = TOTAL_STUDENTS_DEFAULT
    if "--students" in args:
        total_students = int(args[args.index("--students") + 1])

    if not reset:
        print("Refusing to run without --reset: seed-demo truncates the database first.")
        print("Re-run as: python -m app.cli seed-demo --reset")
        raise SystemExit(1)

    run_seed_demo(reset=reset, total_students=total_students)


COMMANDS = {"seed": seed, "seed-demo": seed_demo}

if __name__ == "__main__":
    name = sys.argv[1] if len(sys.argv) > 1 else ""
    command = COMMANDS.get(name)
    if command is None:
        print(f"Usage: python -m app.cli [{' | '.join(COMMANDS)}]")
        raise SystemExit(1)
    command()
