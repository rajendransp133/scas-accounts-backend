"""Aadhaar at admission: mandatory, 12 digits, and one live entry per number.

A cancelled admission releases its Aadhaar so the same person can re-apply;
anyone else already holding the number blocks with a 409 that names them.
"""

from fastapi.testclient import TestClient


def _admission_payload(academics: dict, **overrides) -> dict:
    payload = {
        "batch_id": academics["batch"]["id"],
        "name": "Asha Rao",
        "admitted_on": "2026-06-01",
        "phone": "9840012345",
        "date_of_birth": "2006-01-15",
        "gender": "female",
        "address": "12 Anna Salai, Chennai",
        "guardian_name": "Mr. Rao",
        "guardian_phone": "9840098765",
        "aadhaar_no": "912345678901",
        "ref_teacher_id": academics["teacher"]["id"],
    }
    payload.update(overrides)
    return payload


def test_admission_requires_aadhaar_and_teacher(admin: TestClient, academics: dict):
    body = _admission_payload(academics)
    del body["aadhaar_no"]
    assert admin.post("/admissions", json=body).status_code == 422

    body = _admission_payload(academics)
    del body["ref_teacher_id"]
    assert admin.post("/admissions", json=body).status_code == 422


def test_aadhaar_must_be_twelve_digits(admin: TestClient, academics: dict):
    for bad in ("12345", "9123456789012", "91234567890a", "9123 5678901"):
        res = admin.post("/admissions", json=_admission_payload(academics, aadhaar_no=bad))
        assert res.status_code == 422, f"{bad!r} should be rejected, got {res.status_code}"


def test_admission_rejects_an_unknown_teacher(admin: TestClient, academics: dict):
    res = admin.post(
        "/admissions", json=_admission_payload(academics, ref_teacher_id="nope")
    )
    assert res.status_code == 404
    assert "teacher" in res.json()["detail"].lower()


def test_duplicate_aadhaar_is_blocked_and_names_the_existing_student(
    admin: TestClient, academics: dict, admit
):
    first = admit("Asha Rao", aadhaar_no="912345678901")

    res = admin.post(
        "/admissions",
        json=_admission_payload(academics, name="Impostor", aadhaar_no="912345678901"),
    )
    assert res.status_code == 409
    detail = res.json()["detail"]
    assert "Asha Rao" in detail
    assert first["application_no"] in detail


def test_a_cancelled_admission_releases_its_aadhaar(
    admin: TestClient, academics: dict, admit
):
    first = admit("Asha Rao", aadhaar_no="912345678901")
    admin.post(
        f"/students/{first['id']}/cancel-admission", json={"reason": "Did not join"}
    )

    res = admin.post(
        "/admissions",
        json=_admission_payload(academics, name="Asha Rao (returning)", aadhaar_no="912345678901"),
    )
    assert res.status_code == 201, res.text


def test_edit_blocks_a_duplicate_aadhaar_too(admin: TestClient, admit):
    admit("Holder", aadhaar_no="912345678901")
    other = admit("Other Student", aadhaar_no="912345678902")

    res = admin.patch(f"/students/{other['id']}", json={"aadhaar_no": "912345678901"})
    assert res.status_code == 409
    assert "Holder" in res.json()["detail"]


def test_edit_can_backfill_and_reassign(admin: TestClient, academics: dict, admit):
    """The edit form is how legacy students get their Aadhaar/teacher set."""
    student = admit("Asha Rao")
    other_teacher = admin.post(
        "/teachers",
        json={"dept_id": academics["dept"]["id"], "name": "Prof. Iyer", "phone": "9555555555"},
    ).json()

    res = admin.patch(
        f"/students/{student['id']}",
        json={"aadhaar_no": "912399999999", "ref_teacher_id": other_teacher["id"]},
    )
    assert res.status_code == 200, res.text
    assert res.json()["aadhaar_no"] == "912399999999"
    assert res.json()["ref_teacher_id"] == other_teacher["id"]

    detail = admin.get(f"/students/{student['id']}").json()
    assert detail["ref_teacher_name"] == "Prof. Iyer"

    # An edit with an unknown teacher is rejected outright.
    res = admin.patch(f"/students/{student['id']}", json={"ref_teacher_id": "nope"})
    assert res.status_code == 404

    # A malformed Aadhaar never reaches the service.
    res = admin.patch(f"/students/{student['id']}", json={"aadhaar_no": "123"})
    assert res.status_code == 422
