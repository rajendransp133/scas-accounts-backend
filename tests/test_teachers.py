"""The teachers master — reference data every admission points at."""

from fastapi.testclient import TestClient


def test_teacher_crud_round_trip(admin: TestClient, academics: dict):
    dept = academics["dept"]

    res = admin.post(
        "/teachers", json={"dept_id": dept["id"], "name": "Dr. Kumar", "phone": "9111111111"}
    )
    assert res.status_code == 201, res.text
    teacher = res.json()
    assert teacher["dept_name"] == dept["name"]

    res = admin.put(
        f"/teachers/{teacher['id']}",
        json={"dept_id": dept["id"], "name": "Dr. Kumar S", "phone": "9222222222"},
    )
    assert res.status_code == 200, res.text
    assert res.json()["name"] == "Dr. Kumar S"

    names = [t["name"] for t in admin.get("/teachers").json()["items"]]
    # Prof. Meena is seeded by the academics fixture; ordering is by name.
    assert names == sorted(names)
    assert "Dr. Kumar S" in names
    assert "Prof. Meena" in names


def test_teacher_requires_a_real_department(admin: TestClient, academics: dict):
    res = admin.post(
        "/teachers", json={"dept_id": "nope", "name": "Ghost", "phone": "9000000000"}
    )
    assert res.status_code == 404
    assert "department" in res.json()["detail"].lower()


def test_teacher_list_filters_by_department(admin: TestClient, academics: dict):
    other = admin.post("/departments", json={"code": "MTH", "name": "Mathematics"}).json()
    admin.post(
        "/teachers", json={"dept_id": other["id"], "name": "Dr. Gauss", "phone": "9333333333"}
    )

    filtered = admin.get(f"/teachers?dept_id={other['id']}").json()["items"]
    assert [t["name"] for t in filtered] == ["Dr. Gauss"]


def test_accounts_staff_can_manage_teachers(accounts: TestClient):
    """Accounts runs admissions, and every admission names a teacher — so the
    teachers master is open to both roles, like departments."""
    dept = accounts.post("/departments", json={"code": "PHY", "name": "Physics"}).json()
    res = accounts.post(
        "/teachers", json={"dept_id": dept["id"], "name": "Dr. Bose", "phone": "9444444444"}
    )
    assert res.status_code == 201, res.text
    assert accounts.get("/teachers").status_code == 200


def test_students_filter_by_reference_teacher(admin: TestClient, academics: dict, admit):
    other = admin.post(
        "/teachers",
        json={"dept_id": academics["dept"]["id"], "name": "Prof. Iyer", "phone": "9555555555"},
    ).json()

    meena_student = admit("Meena's Student")
    iyer_student = admit("Iyer's Student", ref_teacher_id=other["id"])

    rows = admin.get(f"/students?ref_teacher_id={other['id']}").json()["items"]
    assert [r["id"] for r in rows] == [iyer_student["id"]]
    assert rows[0]["ref_teacher_name"] == "Prof. Iyer"

    # And the unfiltered list still carries the joined teacher name per row.
    all_rows = {r["id"]: r for r in admin.get("/students").json()["items"]}
    assert all_rows[meena_student["id"]]["ref_teacher_name"] == "Prof. Meena"
