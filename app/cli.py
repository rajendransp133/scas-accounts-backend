"""Management commands.

    uv run python -m app.cli seed     # create the initial owner login

Minimal by design: one admin account, no demo data. Departments, courses, batches
and fee structures are built through the UI.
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


COMMANDS = {"seed": seed}

if __name__ == "__main__":
    name = sys.argv[1] if len(sys.argv) > 1 else ""
    command = COMMANDS.get(name)
    if command is None:
        print(f"Usage: python -m app.cli [{' | '.join(COMMANDS)}]")
        raise SystemExit(1)
    command()
