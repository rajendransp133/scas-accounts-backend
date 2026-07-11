import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def enrolled(admin: TestClient, admit):
    """Confirmed student: admission 5,000 + tuition 50,000 + lab 5,000 = 60,000."""
    student = admit()
    admin.post(f"/students/{student['id']}/confirm")
    detail = admin.get(f"/students/{student['id']}").json()
    return {
        "id": student["id"],
        "ledgers": {l["fee_type"]: l["id"] for l in detail["ledgers"]},
    }


def ledgers_of(admin: TestClient, student_id: str) -> dict:
    detail = admin.get(f"/students/{student_id}").json()
    return {l["fee_type"]: l for l in detail["ledgers"]}


def test_the_dropout_processing_fee_survives_a_waive_everything(admin: TestClient, enrolled):
    """THE ordering invariant: waivers are applied BEFORE the exit fee is raised,
    so the fee can never be caught up in the write-off. It is charged on the way
    out and is not waivable — even when the operator waives every line they were
    shown."""
    waivers = [{"ledger_id": lid, "waive": True} for lid in enrolled["ledgers"].values()]

    res = admin.post(
        f"/students/{enrolled['id']}/dropout",
        json={"reason": "Left the college", "waivers": waivers},
    )
    assert res.status_code == 200

    ledgers = ledgers_of(admin, enrolled["id"])
    assert ledgers["dropout_processing"]["amount_due"] == 2000
    assert ledgers["dropout_processing"]["balance"] == 2000

    # Everything they *were* shown is written off; only the exit fee remains.
    assert ledgers["tuition"]["balance"] == 0
    assert ledgers["lab"]["balance"] == 0
    assert admin.get(f"/students/{enrolled['id']}").json()["balance"] == 2000


def test_waiving_everything_leaves_the_student_pending_dues_not_cleared(
    admin: TestClient, enrolled
):
    """The corollary: because the exit fee is raised after the waivers, a student
    who waived everything still owes it — so they reconcile to pending_dues."""
    waivers = [{"ledger_id": lid, "waive": True} for lid in enrolled["ledgers"].values()]

    res = admin.post(
        f"/students/{enrolled['id']}/dropout", json={"reason": "Left", "waivers": waivers}
    )

    assert res.json()["status"] == "dropout_pending_dues"


def test_a_kept_line_stays_payable(admin: TestClient, enrolled):
    """waive: false means the college still intends to collect it."""
    res = admin.post(
        f"/students/{enrolled['id']}/dropout",
        json={
            "reason": "Left",
            "waivers": [
                {"ledger_id": enrolled["ledgers"]["tuition"], "waive": False},
                {"ledger_id": enrolled["ledgers"]["lab"], "waive": True},
                {"ledger_id": enrolled["ledgers"]["admission"], "waive": True},
            ],
        },
    ).json()

    ledgers = ledgers_of(admin, enrolled["id"])
    assert ledgers["tuition"]["balance"] == 50000  # kept payable
    assert ledgers["lab"]["balance"] == 0  # waived
    assert res["status"] == "dropout_pending_dues"


def test_a_waiver_lowers_amount_due_rather_than_adding_a_credit(admin: TestClient, enrolled):
    """A write-off is recorded by pulling amount_due down to what was actually
    collected — there is no credit row, and no negative receipt."""
    tuition = enrolled["ledgers"]["tuition"]
    admin.post(
        "/payments", json={"lines": [{"ledger_id": tuition, "amount_paid": 20000}], "mode": "cash"}
    )

    admin.post(
        f"/students/{enrolled['id']}/dropout",
        json={"reason": "Left", "waivers": [{"ledger_id": tuition, "waive": True}]},
    )

    row = ledgers_of(admin, enrolled["id"])["tuition"]
    assert row["amount_due"] == 20000  # pulled down from 50,000 to what was paid
    assert row["amount_paid"] == 20000
    assert row["balance"] == 0
    assert row["payment_status"] == "paid"


def test_every_waiver_is_audited_with_its_amount(admin: TestClient, enrolled):
    """A write-off is money the college chose not to collect — the owner has to be
    able to see who chose that."""
    admin.post(
        f"/students/{enrolled['id']}/dropout",
        json={
            "reason": "Left",
            "waivers": [
                {"ledger_id": enrolled["ledgers"]["tuition"], "waive": True},
                {"ledger_id": enrolled["ledgers"]["lab"], "waive": True},
            ],
        },
    )

    waived = [a for a in admin.get("/audit-log").json() if a["action"] == "fee_waived"]

    assert len(waived) == 2
    assert sorted(a["amount"] for a in waived) == [5000, 50000]
    assert all(a["actor_name"] == "Owner" for a in waived)


def test_the_actor_comes_from_the_token_not_the_request(admin: TestClient, enrolled):
    """The old client-side workflow took `actorId` as an argument, meaning the
    caller told the audit log who they were. It now comes from the JWT."""
    admin.post(f"/students/{enrolled['id']}/dropout", json={"reason": "Left", "waivers": []})

    entry = next(a for a in admin.get("/audit-log").json() if a["action"] == "dropout_initiated")

    assert entry["actor_name"] == "Owner"


def test_clearing_the_balance_moves_a_dropout_to_cleared(admin: TestClient, enrolled):
    admin.post(
        f"/students/{enrolled['id']}/dropout",
        json={
            "reason": "Left",
            "waivers": [{"ledger_id": lid, "waive": True} for lid in enrolled["ledgers"].values()],
        },
    )
    assert admin.get(f"/students/{enrolled['id']}").json()["student"]["status"] == "dropout_pending_dues"

    exit_fee = ledgers_of(admin, enrolled["id"])["dropout_processing"]["id"]
    admin.post(
        "/payments", json={"lines": [{"ledger_id": exit_fee, "amount_paid": 2000}], "mode": "cash"}
    )

    assert admin.get(f"/students/{enrolled['id']}").json()["student"]["status"] == "dropout_cleared"


def test_cancelling_the_receipt_puts_a_cleared_dropout_back_into_pending_dues(
    admin: TestClient, enrolled
):
    """Reconcile runs on cancellation too — voiding the payment must restore both
    the balance and the status."""
    admin.post(
        f"/students/{enrolled['id']}/dropout",
        json={
            "reason": "Left",
            "waivers": [{"ledger_id": lid, "waive": True} for lid in enrolled["ledgers"].values()],
        },
    )
    exit_fee = ledgers_of(admin, enrolled["id"])["dropout_processing"]["id"]
    paid = admin.post(
        "/payments", json={"lines": [{"ledger_id": exit_fee, "amount_paid": 2000}], "mode": "cash"}
    ).json()
    assert admin.get(f"/students/{enrolled['id']}").json()["student"]["status"] == "dropout_cleared"

    admin.post(f"/receipts/{paid['receipt_no']}/cancel", json={"reason": "Bounced"})

    assert (
        admin.get(f"/students/{enrolled['id']}").json()["student"]["status"]
        == "dropout_pending_dues"
    )


def test_reconcile_never_touches_a_graduate_who_still_owes_money(admin: TestClient, enrolled):
    """The guard that matters most. A graduate can leave owing money; payments and
    cancellations both run reconcile. Without the exemption, settling a graduate's
    leftover dues would silently reclassify them as a dropout."""
    admin.post("/students/graduate", json={"student_ids": [enrolled["id"]]})
    assert admin.get(f"/students/{enrolled['id']}").json()["student"]["status"] == "graduated"

    # Pay off everything they still owed.
    for fee_type, ledger_id in enrolled["ledgers"].items():
        row = ledgers_of(admin, enrolled["id"])[fee_type]
        admin.post(
            "/payments",
            json={
                "lines": [{"ledger_id": ledger_id, "amount_paid": row["balance"]}],
                "mode": "cash",
            },
        )

    after = admin.get(f"/students/{enrolled['id']}").json()
    assert after["balance"] == 0
    assert after["student"]["status"] == "graduated"  # NOT dropout_cleared


def test_reconcile_never_touches_an_active_student(admin: TestClient, enrolled):
    admin.post(
        "/payments",
        json={
            "lines": [{"ledger_id": enrolled["ledgers"]["admission"], "amount_paid": 5000}],
            "mode": "cash",
        },
    )

    assert admin.get(f"/students/{enrolled['id']}").json()["student"]["status"] == "active"


def test_a_dropout_cannot_be_initiated_twice(admin: TestClient, enrolled):
    admin.post(f"/students/{enrolled['id']}/dropout", json={"reason": "Left", "waivers": []})

    res = admin.post(f"/students/{enrolled['id']}/dropout", json={"reason": "Again", "waivers": []})

    assert res.status_code == 400


def test_a_graduate_cannot_drop_out(admin: TestClient, enrolled):
    admin.post("/students/graduate", json={"student_ids": [enrolled["id"]]})

    res = admin.post(f"/students/{enrolled['id']}/dropout", json={"reason": "Left", "waivers": []})

    assert res.status_code == 400


def test_a_waiver_cannot_reach_another_students_ledger(admin: TestClient, admit, enrolled):
    """The waiver list is client-supplied — it must be checked against ownership."""
    victim = admit("Someone Else")
    admin.post(f"/students/{victim['id']}/confirm")
    victim_ledgers = ledgers_of(admin, victim["id"])
    victim_tuition = victim_ledgers["tuition"]["id"]

    admin.post(
        f"/students/{enrolled['id']}/dropout",
        json={"reason": "Left", "waivers": [{"ledger_id": victim_tuition, "waive": True}]},
    )

    # The victim's tuition is untouched.
    assert ledgers_of(admin, victim["id"])["tuition"]["balance"] == 50000


def test_the_dropout_records_a_status_history_entry(admin: TestClient, enrolled):
    admin.post(f"/students/{enrolled['id']}/dropout", json={"reason": "Family reasons", "waivers": []})

    history = admin.get(f"/students/{enrolled['id']}").json()["status_history"]
    entry = next(h for h in history if h["to_status"] == "dropout_initiated")

    assert entry["from_status"] == "active"
    assert entry["reason"] == "Family reasons"
