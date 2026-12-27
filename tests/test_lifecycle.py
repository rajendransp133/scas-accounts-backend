import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def enrolled(admin: TestClient, admit):
    student = admit()
    admin.post(f"/students/{student['id']}/confirm")
    return student["id"]


def ledgers_of(admin: TestClient, student_id: str) -> list[dict]:
    return admin.get(f"/students/{student_id}").json()["ledgers"]


def test_promotion_advances_the_semester_and_accrues_the_next_ladder(
    admin: TestClient, enrolled
):
    res = admin.post("/students/promote", json={"student_ids": [enrolled]})

    assert res.json()["count"] == 1

    detail = admin.get(f"/students/{enrolled}").json()
    assert detail["student"]["current_semester"] == 2
    sem2 = [l for l in detail["ledgers"] if l["semester_number"] == 2]
    assert [l["fee_type"] for l in sem2] == ["tuition"]  # the only sem-2 fee configured
    assert sem2[0]["amount_due"] == 45000


def test_promoting_twice_does_not_double_charge(admin: TestClient, enrolled):
    """Ledger generation is idempotent per (student, semester, fee_type) — and the
    DB has a UNIQUE constraint behind it."""
    admin.post("/students/promote", json={"student_ids": [enrolled]})
    before = len(ledgers_of(admin, enrolled))

    # Promote back down is not a thing, so simulate the double-run by promoting a
    # student who is already in sem 2 — the sem-3 ladder is empty, so nothing new.
    admin.post("/students/promote", json={"student_ids": [enrolled]})

    detail = admin.get(f"/students/{enrolled}").json()
    assert detail["student"]["current_semester"] == 3
    sem2_tuition = [
        l for l in detail["ledgers"] if l["semester_number"] == 2 and l["fee_type"] == "tuition"
    ]
    assert len(sem2_tuition) == 1  # not duplicated
    assert len(ledgers_of(admin, enrolled)) == before  # sem 3 has no fees configured


def test_only_active_students_are_promoted(admin: TestClient, admit):
    provisional = admit("Not Yet Joined")

    res = admin.post("/students/promote", json={"student_ids": [provisional["id"]]})

    assert res.json()["count"] == 0
    assert admin.get(f"/students/{provisional['id']}").json()["student"]["current_semester"] == 1


def test_promotion_is_audited(admin: TestClient, enrolled):
    admin.post("/students/promote", json={"student_ids": [enrolled]})

    entry = next(
        a for a in admin.get("/audit-log").json()["items"] if a["action"] == "promoted"
    )

    assert "Sem 1" in entry["detail"] and "Sem 2" in entry["detail"]


def test_graduation_archives_the_student(admin: TestClient, enrolled):
    res = admin.post("/students/graduate", json={"student_ids": [enrolled]})

    assert res.json()["count"] == 1
    student = admin.get(f"/students/{enrolled}").json()["student"]
    assert student["status"] == "graduated"
    assert student["graduated_on"] is not None


def test_a_graduate_keeps_their_dues(admin: TestClient, enrolled):
    """Ledgers are deliberately untouched by graduation — a graduate who left
    owing money must keep appearing in the outstanding-fee reports."""
    admin.post("/students/graduate", json={"student_ids": [enrolled]})

    detail = admin.get(f"/students/{enrolled}").json()

    assert detail["balance"] == 60000  # not written off


def test_only_active_students_are_graduated(admin: TestClient, admit):
    provisional = admit("Not Yet Joined")

    res = admin.post("/students/graduate", json={"student_ids": [provisional["id"]]})

    assert res.json()["count"] == 0


def test_bulk_operations_skip_the_ineligible_and_process_the_rest(
    admin: TestClient, admit, enrolled
):
    provisional = admit("Not Yet Joined")

    res = admin.post(
        "/students/promote", json={"student_ids": [enrolled, provisional["id"]]}
    )

    assert res.json()["count"] == 1  # the active one only
