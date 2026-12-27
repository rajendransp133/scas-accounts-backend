"""The generated numbers, and the concurrency the old client-side `max + 1`
generators could not survive."""

from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.core.config import settings
from app.services.sequences import next_application_no


def test_application_numbers_are_sequential(admin: TestClient, admit):
    first = admit("One")
    second = admit("Two")

    assert first["application_no"].endswith("-0001")
    assert second["application_no"].endswith("-0002")


def test_roll_numbers_are_scoped_per_batch(admin: TestClient, academics, admit):
    """Two batches of the same course each start their roll numbers at 001."""
    other_batch = admin.post(
        "/batches",
        json={"course_id": academics["course"]["id"], "start_year": 2025},
    ).json()

    a = admit("First Batch Student")
    admin.post(f"/students/{a['id']}/confirm")

    b = admin.post(
        "/admissions",
        json={
            "batch_id": other_batch["id"],
            "name": "Second Batch Student",
            "admitted_on": "2026-06-01",
            "phone": "9840012346",
            "date_of_birth": "2006-01-15",
            "gender": "female",
            "address": "12 Anna Salai, Chennai",
            "guardian_name": "Mr. Rao",
            "guardian_phone": "9840098765",
            "aadhaar_no": "912345678001",
            "ref_teacher_id": academics["teacher"]["id"],
        },
    ).json()
    admin.post(f"/students/{b['id']}/confirm")

    admin.post(f"/batches/{a['batch_id']}/generate-roll-numbers")
    admin.post(f"/batches/{other_batch['id']}/generate-roll-numbers")

    a_roll = admin.get(f"/students/{a['id']}").json()["student"]["roll_no"]
    b_roll = admin.get(f"/students/{b['id']}").json()["student"]["roll_no"]

    assert a_roll == "BT-CSE-2024-001"
    assert b_roll == "BT-CSE-2025-001"  # its own sequence, not -002


def test_a_rolled_back_admission_does_not_burn_an_application_number(engine):
    """Because the counter is taken inside the caller's transaction, an admission
    that fails must not leave a hole in the sequence."""
    factory = sessionmaker(bind=engine, future=True)

    with factory() as db:
        db.execute(text("DELETE FROM counters"))
        db.commit()

    with factory() as db:
        first = next_application_no(db)
        db.rollback()  # the admission failed

    with factory() as db:
        second = next_application_no(db)
        db.commit()

    assert first.endswith("-0001")
    assert second.endswith("-0001")  # reused, not skipped to -0002


def test_concurrent_admissions_never_collide(engine):
    """The heart of it. The old JS generator read max(existing) + 1, so two
    cashiers admitting at the same moment both computed the same number. The row
    lock on `counters` serialises them.

    Run for real: 20 threads, 20 genuinely concurrent transactions.
    """
    concurrent_engine = create_engine(settings.test_database_url, pool_size=25, max_overflow=5)
    factory = sessionmaker(bind=concurrent_engine, future=True)

    with factory() as db:
        db.execute(text("DELETE FROM counters"))
        db.commit()

    def mint() -> str:
        with factory() as db:
            number = next_application_no(db)
            db.commit()
            return number

    with ThreadPoolExecutor(max_workers=20) as pool:
        numbers = list(pool.map(lambda _: mint(), range(20)))

    concurrent_engine.dispose()

    assert len(set(numbers)) == 20, f"duplicate application numbers minted: {numbers}"
    suffixes = sorted(int(n.split("-")[-1]) for n in numbers)
    assert suffixes == list(range(1, 21))  # a dense 1..20, no gaps and no repeats


def test_the_unique_constraint_backs_the_sequence_up(engine):
    """Belt and braces: even if the counter were bypassed, the database refuses a
    duplicate application number."""
    from sqlalchemy.exc import IntegrityError

    factory = sessionmaker(bind=engine, future=True)
    with factory() as db:
        db.execute(
            text(
                "INSERT INTO departments (id, code, name) VALUES ('d1', 'X', 'X')"
            )
        )
        db.execute(
            text(
                "INSERT INTO courses (id, dept_id, code, name, level, duration_years)"
                " VALUES ('c1', 'd1', 'C', 'C', 'UG', 3)"
            )
        )
        db.execute(
            text(
                "INSERT INTO batches (id, course_id, batch_name, start_year, end_year)"
                " VALUES ('b1', 'c1', '2024-27', 2024, 2027)"
            )
        )
        insert = (
            "INSERT INTO students (id, batch_id, application_no, name, current_semester,"
            " status, admitted_on, phone, date_of_birth, gender, address, guardian_name,"
            " guardian_phone) VALUES (:id, 'b1', 'APP-2026-0001', 'X', 1,"
            " 'provisional', '2026-01-01', '9840000000', '2000-01-01', 'other', 'X',"
            " 'X', '9840000000')"
        )
        db.execute(text(insert), {"id": "s1"})
        db.commit()

        try:
            db.execute(text(insert), {"id": "s2"})
            db.commit()
            raise AssertionError("the database accepted a duplicate application number")
        except IntegrityError:
            db.rollback()
