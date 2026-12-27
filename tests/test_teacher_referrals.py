"""The teacher-referral report: who brought students in, how many of them
dropped out, and how much of their referrals' fees is still unpaid."""

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def referrals(admin: TestClient, academics: dict, admit):
    """Teacher A (the academics fixture's) refers three students:
    - "Payer"  — confirmed, everything paid (60,000)
    - "Ower"   — confirmed, nothing paid
    - "Leaver" — confirmed, dropped out owing everything (+2,000 exit fee)
    Teacher B refers one provisional student (owes the 5,000 admission fee)."""
    teacher_a = academics["teacher"]
    teacher_b = admin.post(
        "/teachers",
        json={"dept_id": academics["dept"]["id"], "name": "Prof. Kumar", "phone": "9000000002"},
    ).json()

    payer = admit("Payer")
    ower = admit("Ower")
    leaver = admit("Leaver")
    other = admit("Newcomer", ref_teacher_id=teacher_b["id"])

    for s in (payer, ower, leaver):
        admin.post(f"/students/{s['id']}/confirm")

    ledgers = {
        l["fee_type"]: l["id"]
        for l in admin.get(f"/students/{payer['id']}").json()["ledgers"]
    }
    admin.post(
        "/payments",
        json={
            "lines": [
                {"ledger_id": ledgers["admission"], "amount_paid": 5000},
                {"ledger_id": ledgers["tuition"], "amount_paid": 50000},
                {"ledger_id": ledgers["lab"], "amount_paid": 5000},
            ],
            "mode": "cash",
        },
    )
    admin.post(f"/students/{leaver['id']}/dropout", json={"reason": "Left", "waivers": []})

    return {
        "teacher_a": teacher_a,
        "teacher_b": teacher_b,
        "payer": payer,
        "ower": ower,
        "leaver": leaver,
        "other": other,
    }


def test_the_rollup_counts_dropouts_and_non_payers_per_teacher(
    admin: TestClient, referrals
):
    report = admin.get("/reports/teacher-referrals").json()
    by_name = {r["teacher_name"]: r for r in report["rows"]}

    a = by_name["Prof. Meena"]
    assert a["referred"] == 3
    assert a["active"] == 2  # payer + ower; the leaver moved to a dropout status
    assert a["dropped_out"] == 1
    assert a["unpaid_students"] == 2  # the ower and the leaver still owe
    # payer 60,000 + ower 60,000 + leaver 60,000 + 2,000 exit fee
    assert a["total_due"] == 182000
    assert a["total_paid"] == 60000
    assert a["total_balance"] == 122000

    b = by_name["Prof. Kumar"]
    assert b["referred"] == 1
    assert b["dropped_out"] == 0
    assert b["unpaid_students"] == 1  # the provisional owes the admission fee
    assert b["total_due"] == 5000

    summary = report["summary"]
    assert summary["teachers"] == 2
    assert summary["referred"] == 4
    assert summary["dropped_out"] == 1
    assert summary["unpaid_students"] == 3
    assert summary["total_due"] == 187000
    assert summary["total_balance"] == 127000


def test_the_rollup_orders_by_referred_and_keeps_zero_referral_teachers(
    admin: TestClient, academics: dict, referrals
):
    idle = admin.post(
        "/teachers",
        json={"dept_id": academics["dept"]["id"], "name": "Prof. Idle", "phone": "9000000003"},
    ).json()

    report = admin.get("/reports/teacher-referrals").json()

    assert [r["teacher_name"] for r in report["rows"]] == [
        "Prof. Meena",
        "Prof. Kumar",
        "Prof. Idle",
    ]
    idle_row = report["rows"][2]
    assert idle_row["teacher_id"] == idle["id"]
    assert idle_row["referred"] == 0
    assert idle_row["total_due"] == 0
    assert idle_row["total_balance"] == 0


def test_the_payment_status_filter_narrows_the_counts(admin: TestClient, referrals):
    report = admin.get("/reports/teacher-referrals?payment_status=paid").json()
    by_name = {r["teacher_name"]: r for r in report["rows"]}

    # Only the payer survives the filter — every teacher row recounts.
    assert by_name["Prof. Meena"]["referred"] == 1
    assert by_name["Prof. Meena"]["total_balance"] == 0
    assert by_name["Prof. Kumar"]["referred"] == 0
    assert report["summary"]["referred"] == 1


def test_the_student_status_filter_narrows_to_the_dropout(admin: TestClient, referrals):
    report = admin.get(
        "/reports/teacher-referrals?student_status=dropout_pending_dues"
    ).json()
    by_name = {r["teacher_name"]: r for r in report["rows"]}

    assert by_name["Prof. Meena"]["referred"] == 1
    assert by_name["Prof. Meena"]["dropped_out"] == 1
    assert by_name["Prof. Meena"]["total_due"] == 62000  # fees + the exit fee


def test_the_drill_down_lists_the_teachers_students(admin: TestClient, referrals):
    teacher_id = referrals["teacher_a"]["id"]

    rows = admin.get(f"/reports/teacher-referrals/{teacher_id}/students").json()["items"]

    assert [r["student_name"] for r in rows] == ["Leaver", "Ower", "Payer"]
    by_name = {r["student_name"] for r in rows}
    assert by_name == {"Leaver", "Ower", "Payer"}
    per = {r["student_name"]: r for r in rows}
    assert per["Payer"]["payment_status"] == "paid"
    assert per["Payer"]["balance"] == 0
    assert per["Ower"]["payment_status"] == "unpaid"
    assert per["Ower"]["balance"] == 60000
    assert per["Leaver"]["status"] == "dropout_pending_dues"
    assert per["Leaver"]["balance"] == 62000

    # The drill-down balances must agree with the student hub itself.
    detail = admin.get(f"/students/{referrals['ower']['id']}").json()
    assert per["Ower"]["balance"] == detail["balance"]


def test_the_drill_down_404s_for_an_unknown_teacher(admin: TestClient, referrals):
    assert admin.get("/reports/teacher-referrals/nope/students").status_code == 404


def test_accounts_staff_can_read_the_referral_report(accounts: TestClient):
    """Teachers (and their referrals) are operational data, open to both roles.
    The admin/accounts fixtures share one client, so this test seeds its own
    teacher as the accounts user rather than mixing the two fixtures."""
    dept = accounts.post("/departments", json={"code": "PHY", "name": "Physics"}).json()
    teacher = accounts.post(
        "/teachers", json={"dept_id": dept["id"], "name": "Dr. Bose", "phone": "9444444444"}
    ).json()

    assert accounts.get("/reports/teacher-referrals").status_code == 200
    assert (
        accounts.get(
            f"/reports/teacher-referrals/{teacher['id']}/students"
        ).status_code
        == 200
    )
