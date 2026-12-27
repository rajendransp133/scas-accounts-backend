import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Student


@pytest.fixture
def enrolled(admin: TestClient, admit):
    """Confirmed student: admission 5,000 + tuition 50,000 (batch override) +
    lab 5,000 = 60,000 owed at semester 1."""
    student = admit()
    admin.post(f"/students/{student['id']}/confirm")
    detail = admin.get(f"/students/{student['id']}").json()
    return {
        "id": student["id"],
        "ledgers": {l["fee_type"]: l["id"] for l in detail["ledgers"]},
    }


def pay_off(admin: TestClient, student_id: str) -> None:
    detail = admin.get(f"/students/{student_id}").json()
    for ledger in detail["ledgers"]:
        if ledger["balance"] <= 0:
            continue
        admin.post(
            "/payments",
            json={
                "lines": [{"ledger_id": ledger["id"], "amount_paid": ledger["balance"]}],
                "mode": "cash",
            },
        )


def set_semester(db: Session, student_id: str, semester: int) -> None:
    student = db.execute(select(Student).where(Student.id == student_id)).scalar_one()
    student.current_semester = semester
    db.commit()


def test_a_fully_paid_student_mid_course_is_promoted(admin: TestClient, enrolled):
    pay_off(admin, enrolled["id"])

    res = admin.post("/students/advance", json={"student_ids": [enrolled["id"]]})

    assert res.json() == {"promoted": 1, "graduated": 0, "dropped_out": 0, "promoted_with_dues": 0}
    student = admin.get(f"/students/{enrolled['id']}").json()["student"]
    assert student["current_semester"] == 2
    assert student["status"] == "active"


def test_an_unpaid_student_mid_course_is_dropped_out_instead_of_promoted(
    admin: TestClient, enrolled
):
    """No dues cleared means no No Due Certificate — so instead of moving up a
    semester, the student is diverted into the normal dropout flow."""
    res = admin.post("/students/advance", json={"student_ids": [enrolled["id"]]})

    assert res.json() == {"promoted": 0, "graduated": 0, "dropped_out": 1, "promoted_with_dues": 0}
    student = admin.get(f"/students/{enrolled['id']}").json()["student"]
    assert student["current_semester"] == 1  # never advanced
    assert student["status"] == "dropout_pending_dues"

    ledgers = {
        l["fee_type"]: l for l in admin.get(f"/students/{enrolled['id']}").json()["ledgers"]
    }
    assert ledgers["dropout_processing"]["amount_due"] == 2000  # exit fee charged


def test_a_fully_paid_student_at_the_final_semester_graduates(
    admin: TestClient, enrolled, db: Session
):
    pay_off(admin, enrolled["id"])
    set_semester(db, enrolled["id"], 8)  # duration_years=4 -> final semester 8

    res = admin.post("/students/advance", json={"student_ids": [enrolled["id"]]})

    assert res.json() == {"promoted": 0, "graduated": 1, "dropped_out": 0, "promoted_with_dues": 0}
    student = admin.get(f"/students/{enrolled['id']}").json()["student"]
    assert student["status"] == "graduated"
    assert student["graduated_on"] is not None


def test_an_unpaid_student_at_the_final_semester_is_dropped_out_not_graduated(
    admin: TestClient, enrolled, db: Session
):
    set_semester(db, enrolled["id"], 8)

    res = admin.post("/students/advance", json={"student_ids": [enrolled["id"]]})

    assert res.json() == {"promoted": 0, "graduated": 0, "dropped_out": 1, "promoted_with_dues": 0}
    student = admin.get(f"/students/{enrolled['id']}").json()["student"]
    assert student["status"] != "graduated"
    assert student["graduated_on"] is None


def test_only_active_students_are_advanced(admin: TestClient, admit):
    provisional = admit("Not Yet Joined")

    res = admin.post("/students/advance", json={"student_ids": [provisional["id"]]})

    assert res.json() == {"promoted": 0, "graduated": 0, "dropped_out": 0, "promoted_with_dues": 0}


def test_advance_breaks_down_a_mixed_batch(admin: TestClient, admit):
    """One call, several outcomes: a fully-paid student promotes, an
    unpaid one is diverted — the response tells the operator both counts."""
    paid = admit("Paid Student")
    admin.post(f"/students/{paid['id']}/confirm")
    pay_off(admin, paid["id"])

    unpaid = admit("Unpaid Student")
    admin.post(f"/students/{unpaid['id']}/confirm")

    res = admin.post(
        "/students/advance", json={"student_ids": [paid["id"], unpaid["id"]]}
    )

    assert res.json() == {"promoted": 1, "graduated": 0, "dropped_out": 1, "promoted_with_dues": 0}
