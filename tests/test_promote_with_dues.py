import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Student


@pytest.fixture
def enrolled(admin: TestClient, admit):
    """Confirmed, unpaid student: 60,000 owed at semester 1."""
    student = admit()
    admin.post(f"/students/{student['id']}/confirm")
    return {"id": student["id"]}


def _override(student_id: str, reasons: dict, note: str | None = None) -> dict:
    return {"student_id": student_id, "reason_id": reasons["promotion_override"], "note": note}


def test_the_owner_can_promote_a_student_over_pending_fees(admin: TestClient, enrolled, reasons):
    res = admin.post(
        "/students/advance",
        json={
            "student_ids": [enrolled["id"]],
            "dues_overrides": [_override(enrolled["id"], reasons, "Father's pay delayed")],
        },
    )

    assert res.status_code == 200, res.text
    assert res.json() == {
        "promoted": 0, "graduated": 0, "dropped_out": 0, "promoted_with_dues": 1,
    }
    detail = admin.get(f"/students/{enrolled['id']}").json()
    assert detail["student"]["status"] == "active"
    assert detail["student"]["current_semester"] == 2
    # The old dues carry forward and the new semester is added on top.
    assert detail["balance"] == 60000 + 45000

    entry = next(
        a for a in admin.get("/audit-log").json()["items"] if a["action"] == "promoted_with_dues"
    )
    assert entry["student_id"] == enrolled["id"]
    assert "Fee extension granted" in entry["detail"]
    assert "Father's pay delayed" in entry["detail"]


def test_without_an_override_pending_fees_still_divert_to_dropout(
    admin: TestClient, enrolled, reasons
):
    res = admin.post("/students/advance", json={"student_ids": [enrolled["id"]]})

    assert res.json()["dropped_out"] == 1
    assert res.json()["promoted_with_dues"] == 0


def test_accounts_staff_cannot_override_the_dues_gate(
    admin: TestClient, enrolled, reasons, clerk
):
    res = admin.post(
        "/students/advance",
        json={"student_ids": [enrolled["id"]], "dues_overrides": [_override(enrolled["id"], reasons)]},
        headers=clerk,
    )

    assert res.status_code == 403
    assert admin.get(f"/students/{enrolled['id']}").json()["student"]["current_semester"] == 1


def test_an_override_does_not_let_a_final_semester_student_graduate_owing_money(
    admin: TestClient, db: Session, enrolled, reasons
):
    student = db.execute(select(Student).where(Student.id == enrolled["id"])).scalar_one()
    student.current_semester = 8  # a 4-year course
    db.commit()

    res = admin.post(
        "/students/advance",
        json={"student_ids": [enrolled["id"]], "dues_overrides": [_override(enrolled["id"], reasons)]},
    )

    assert res.json()["dropped_out"] == 1
    assert res.json()["promoted_with_dues"] == 0


def test_an_override_needs_an_active_reason_of_the_right_kind(
    admin: TestClient, enrolled, reasons
):
    wrong_kind = admin.post(
        "/students/advance",
        json={
            "student_ids": [enrolled["id"]],
            "dues_overrides": [
                {"student_id": enrolled["id"], "reason_id": reasons["transfer"]}
            ],
        },
    )
    assert wrong_kind.status_code == 400

    admin.put(f"/reasons/{reasons['promotion_override']}", json={"active": False})
    deactivated = admin.post(
        "/students/advance",
        json={"student_ids": [enrolled["id"]], "dues_overrides": [_override(enrolled["id"], reasons)]},
    )
    assert deactivated.status_code == 400
    assert admin.get(f"/students/{enrolled['id']}").json()["student"]["current_semester"] == 1


def test_a_clean_student_is_promoted_normally_even_if_named_in_the_overrides(
    admin: TestClient, enrolled, reasons
):
    detail = admin.get(f"/students/{enrolled['id']}").json()
    lines = [
        {"ledger_id": l["id"], "amount_paid": l["balance"]} for l in detail["ledgers"] if l["balance"] > 0
    ]
    assert admin.post("/payments", json={"lines": lines, "mode": "cash"}).status_code == 201

    res = admin.post(
        "/students/advance",
        json={"student_ids": [enrolled["id"]], "dues_overrides": [_override(enrolled["id"], reasons)]},
    )

    assert res.json()["promoted"] == 1
    assert res.json()["promoted_with_dues"] == 0
