from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings
from app.core.db import get_db
from app.core.ids import uid
from app.core.security import hash_password
from app.main import app
from app.models import User
from app.models.enums import DEFAULT_FEE_TYPES

BACKEND_DIR = Path(__file__).resolve().parent.parent

TABLES = (
    "audit_log",
    "receipts",
    "misc_receipts",
    "ledgers",
    "status_history",
    "students",
    "fee_structures",
    "batches",
    "courses",
    "departments",
    "users",
    "counters",
    "fee_types",
)


@pytest.fixture(scope="session")
def engine():
    """One test database, built by running the real migrations — so what the tests
    exercise is the schema Alembic actually produces, view and constraints included."""
    eng = create_engine(settings.test_database_url, future=True)

    with eng.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))

    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.attributes["sqlalchemy_url"] = settings.test_database_url
    command.upgrade(cfg, "head")

    yield eng
    eng.dispose()


@pytest.fixture(autouse=True)
def clean_db(engine) -> None:
    """Truncating between tests (rather than wrapping each in a rollback) means the
    handlers commit for real, so anything that only breaks on commit — a deferred
    constraint, the counters row lock — still breaks here.

    `fee_types` is truncated along with everything else since tests add rows to
    it, but it isn't ORM-seeded like the others — the migration seeds it once at
    upgrade time — so it's reseeded by hand right after."""
    with engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {', '.join(TABLES)} RESTART IDENTITY CASCADE"))
        for code, label, is_one_time, protected in DEFAULT_FEE_TYPES:
            conn.execute(
                text(
                    "INSERT INTO fee_types (code, label, is_one_time, protected)"
                    " VALUES (:code, :label, :is_one_time, :protected)"
                ),
                {"code": code, "label": label, "is_one_time": is_one_time, "protected": protected},
            )


@pytest.fixture
def db(engine) -> Iterator[Session]:
    factory = sessionmaker(bind=engine, autoflush=False, future=True)
    with factory() as session:
        yield session


@pytest.fixture
def client(engine) -> Iterator[TestClient]:
    factory = sessionmaker(bind=engine, autoflush=False, future=True)

    def override_get_db() -> Iterator[Session]:
        session = factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def _make_user(db: Session, username: str, password: str, role: str) -> User:
    user = User(
        id=uid(),
        username=username,
        password_hash=hash_password(password),
        name=username.title(),
        role=role,
        active=True,
    )
    db.add(user)
    db.commit()
    return user


def _authed(client: TestClient, db: Session, username: str, role: str) -> TestClient:
    _make_user(db, username, "pw12345", role)
    res = client.post("/auth/login", json={"username": username, "password": "pw12345"})
    assert res.status_code == 200, res.text
    token = res.json()["token"]
    client.headers.update({"Authorization": f"Bearer {token}"})
    return client


@pytest.fixture
def admin(client: TestClient, db: Session) -> TestClient:
    return _authed(client, db, "owner", "admin")


@pytest.fixture
def accounts(client: TestClient, db: Session) -> TestClient:
    return _authed(client, db, "clerk", "accounts")


@pytest.fixture
def academics(admin: TestClient) -> dict:
    """A department → course → batch, with a fee structure: the admission fee, a
    semester-1 tuition, and the one-time dropout processing fee.

    Also creates a batch-specific tuition override, so every test runs against a
    fee structure where the override must win over the course default.
    """
    dept = admin.post("/departments", json={"code": "CSE", "name": "Computer Science"}).json()
    course = admin.post(
        "/courses",
        json={
            "dept_id": dept["id"],
            "code": "BT-CSE",
            "name": "B.Tech CSE",
            "level": "UG",
            "duration_years": 4,
        },
    ).json()
    batch = admin.post(
        "/batches",
        json={"course_id": course["id"], "start_year": 2024},
    ).json()

    def fee(fee_type: str, semester, amount, batch_id=None):
        res = admin.post(
            "/fee-structures",
            json={
                "course_id": course["id"],
                "applicable_batch_id": batch_id,
                "semester_number": semester,
                "fee_type": fee_type,
                "amount": amount,
            },
        )
        assert res.status_code == 201, res.text
        return res.json()

    fee("admission", None, 5000)
    fee("dropout_processing", None, 2000)
    fee("tuition", 1, 45000)  # course-wide default
    fee("tuition", 1, 50000, batch_id=batch["id"])  # batch override — this one wins
    fee("lab", 1, 5000)
    fee("tuition", 2, 45000)

    return {"dept": dept, "course": course, "batch": batch}


@pytest.fixture
def admit(admin: TestClient, academics: dict):
    """Admit a provisional student into the seeded batch."""

    def _admit(name: str = "Asha Rao") -> dict:
        res = admin.post(
            "/admissions",
            json={
                "batch_id": academics["batch"]["id"],
                "name": name,
                "admitted_on": "2026-06-01",
                "phone": "9840012345",
                "date_of_birth": "2006-01-15",
                "gender": "female",
                "address": "12 Anna Salai, Chennai",
                "guardian_name": "Mr. Rao",
                "guardian_phone": "9840098765",
            },
        )
        assert res.status_code == 201, res.text
        return res.json()

    return _admit
