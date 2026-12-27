"""The misc fee types master — the purposes a misc receipt can be issued for.

Unlike ladder fee types (owner-only writes), BOTH roles manage these: accounts
staff issue the receipts, so a new fine category must not wait on the owner.
"""

from datetime import UTC, datetime

from fastapi.testclient import TestClient


def test_accounts_staff_manage_misc_fee_types(accounts: TestClient):
    res = accounts.post("/misc-fee-types", json={"code": "hostel_fine", "label": "Hostel fine"})
    assert res.status_code == 201, res.text

    res = accounts.put("/misc-fee-types/hostel_fine", json={"label": "Hostel Fine"})
    assert res.status_code == 200
    assert res.json()["label"] == "Hostel Fine"

    labels = [t["label"] for t in accounts.get("/misc-fee-types").json()["items"]]
    assert "Hostel Fine" in labels
    assert labels == sorted(labels)  # ordered by label


def test_a_duplicate_misc_fee_type_code_conflicts(admin: TestClient):
    assert admin.post("/misc-fee-types", json={"code": "dup", "label": "One"}).status_code == 201
    res = admin.post("/misc-fee-types", json={"code": "dup", "label": "Two"})
    assert res.status_code == 409
    assert "dup" in res.json()["detail"]


def test_updating_an_unknown_misc_fee_type_404s(admin: TestClient):
    assert admin.put("/misc-fee-types/nope", json={"label": "X"}).status_code == 404


def test_a_misc_receipt_snapshots_the_type_label(admin: TestClient, admit):
    student = admit()

    receipt = admin.post(
        "/misc-receipts",
        json={"student_id": student["id"], "misc_fee_type_code": "fine", "amount": 100, "mode": "cash"},
    ).json()
    assert receipt["misc_fee_type_code"] == "fine"
    assert receipt["fee_label"] == "Fine"

    # A later label edit must NOT rewrite the printed receipt's particulars.
    admin.put("/misc-fee-types/fine", json={"label": "Penalty"})
    row = admin.get("/misc-receipts").json()["items"][0]
    assert row["fee_label"] == "Fine"


def test_a_misc_receipt_requires_a_defined_type(admin: TestClient, admit):
    student = admit()

    res = admin.post(
        "/misc-receipts",
        json={"student_id": student["id"], "misc_fee_type_code": "nope", "amount": 100, "mode": "cash"},
    )
    assert res.status_code == 404
    assert "misc fee type" in res.json()["detail"].lower()

    # And free-text particulars are gone from the request shape entirely.
    res = admin.post(
        "/misc-receipts",
        json={"student_id": student["id"], "fee_label": "Freetext", "amount": 100, "mode": "cash"},
    )
    assert res.status_code == 422


def test_the_misc_receipt_list_filters_by_type(admin: TestClient, admit):
    student = admit()
    for code in ("fine", "fine", "id_card"):
        admin.post(
            "/misc-receipts",
            json={"student_id": student["id"], "misc_fee_type_code": code, "amount": 100, "mode": "cash"},
        )

    fines = admin.get("/misc-receipts?misc_fee_type_code=fine").json()
    assert fines["total"] == 2
    assert all(r["misc_fee_type_code"] == "fine" for r in fines["items"])


def test_collections_summary_breaks_misc_down_by_type(admin: TestClient, admit):
    student = admit()
    admin.post(
        "/misc-receipts",
        json={"student_id": student["id"], "misc_fee_type_code": "fine", "amount": 100, "mode": "cash"},
    )
    admin.post(
        "/misc-receipts",
        json={"student_id": student["id"], "misc_fee_type_code": "fine", "amount": 150, "mode": "cash"},
    )
    cancelled = admin.post(
        "/misc-receipts",
        json={"student_id": student["id"], "misc_fee_type_code": "id_card", "amount": 50, "mode": "cash"},
    ).json()
    admin.post(
        "/misc-receipts",
        json={"student_id": student["id"], "misc_fee_type_code": "id_card", "amount": 75, "mode": "cash"},
    )
    admin.post(f"/misc-receipts/{cancelled['id']}/cancel", json={"reason": "Oops"})

    summary = admin.get("/reports/collections-summary").json()
    by_type = {b["label"]: b for b in summary["by_misc_type"]}

    # Cancelled receipts never count; ordering is by total, largest first.
    assert by_type["Fine"]["total"] == 250
    assert by_type["Fine"]["receipts"] == 2
    assert by_type["Fine"]["cash"] == 250
    assert by_type["ID card"]["total"] == 75
    assert [b["label"] for b in summary["by_misc_type"]] == ["Fine", "ID card"]


def test_the_misc_type_breakdown_respects_the_mode_filter(admin: TestClient, admit):
    student = admit()
    admin.post(
        "/misc-receipts",
        json={"student_id": student["id"], "misc_fee_type_code": "fine", "amount": 100, "mode": "cash"},
    )
    admin.post(
        "/misc-receipts",
        json={
            "student_id": student["id"],
            "misc_fee_type_code": "fine",
            "amount": 200,
            "mode": "upi",
            "upi_txn_time": datetime.now(UTC).isoformat(),
            "upi_payee_name": "Ramesh Kumar",
            "upi_txn_id": "UTR-FINE-1",
        },
    )

    summary = admin.get("/reports/collections-summary?mode=upi").json()
    by_type = {b["label"]: b for b in summary["by_misc_type"]}
    assert by_type["Fine"]["total"] == 200
    assert by_type["Fine"]["upi"] == 200
    assert by_type["Fine"]["cash"] == 0
