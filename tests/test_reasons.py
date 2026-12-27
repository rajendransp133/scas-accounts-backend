from fastapi.testclient import TestClient


def test_the_owner_defines_reasons_and_staff_only_read_them(admin: TestClient, clerk):
    created = admin.post("/reasons", json={"kind": "transfer", "label": "Better fit"})
    assert created.status_code == 201
    assert created.json()["active"] is True

    listed = admin.get("/reasons", params={"kind": "transfer"}, headers=clerk)
    assert [r["label"] for r in listed.json()["items"]] == ["Better fit"]

    assert admin.post(
        "/reasons", json={"kind": "transfer", "label": "Sneaky"}, headers=clerk
    ).status_code == 403
    assert admin.put(
        f"/reasons/{created.json()['id']}", json={"active": False}, headers=clerk
    ).status_code == 403


def test_a_label_is_unique_within_its_kind(admin: TestClient):
    admin.post("/reasons", json={"kind": "transfer", "label": "Same"})

    assert admin.post("/reasons", json={"kind": "transfer", "label": "Same"}).status_code == 409
    # ...but the same wording under another kind is a different reason.
    assert admin.post("/reasons", json={"kind": "readmit", "label": "Same"}).status_code == 201


def test_deactivating_hides_a_reason_without_deleting_it(admin: TestClient):
    row = admin.post("/reasons", json={"kind": "readmit", "label": "Old"}).json()

    admin.put(f"/reasons/{row['id']}", json={"active": False})

    assert admin.get("/reasons", params={"kind": "readmit"}).json()["items"] == []
    everything = admin.get("/reasons", params={"kind": "readmit", "include_inactive": True})
    assert [r["label"] for r in everything.json()["items"]] == ["Old"]
