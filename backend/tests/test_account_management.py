"""Account master-data editing and deletion.

Covers PATCH/DELETE /api/v1/accounts/{id}: validation, audit events, cleanup
of unused profiles/data sources, 409 refusal when imported evidence exists,
role enforcement and cross-tenant isolation.
"""
import uuid

from conftest import make_user, setup_account_profile, upload_csv


def test_account_update_and_validation(client, owner):
    H = owner["headers"]
    r = client.post("/api/v1/accounts",
                    json={"name": "  Cash Desk  ", "account_type": "internal", "currency": "dzd"}, headers=H)
    assert r.status_code == 201, r.text
    a = r.json()
    assert a["name"] == "Cash Desk" and a["account_type"] == "internal" and a["currency"] == "DZD"

    # partial update: only the provided field changes
    r = client.patch(f"/api/v1/accounts/{a['id']}", json={"name": "Cash Desk DZD"}, headers=H)
    assert r.status_code == 200, r.text
    assert r.json() == {"id": a["id"], "name": "Cash Desk DZD", "account_type": "internal", "currency": "DZD"}

    # update type and clear currency (explicit null)
    r = client.patch(f"/api/v1/accounts/{a['id']}", json={"account_type": "bank", "currency": None}, headers=H)
    assert r.status_code == 200, r.text
    assert r.json()["account_type"] == "bank" and r.json()["currency"] is None

    # invalid values rejected, nothing changed
    assert client.patch(f"/api/v1/accounts/{a['id']}", json={"name": "   "}, headers=H).status_code == 422
    assert client.patch(f"/api/v1/accounts/{a['id']}", json={"account_type": "crypto"}, headers=H).status_code == 422
    assert client.patch(f"/api/v1/accounts/{a['id']}", json={"currency": "ZZZ"}, headers=H).status_code == 422
    assert client.patch(f"/api/v1/accounts/{a['id']}", json={"currency": "12"}, headers=H).status_code == 422

    # create validation matches update validation
    assert client.post("/api/v1/accounts", json={"name": "  "}, headers=H).status_code == 422
    assert client.post("/api/v1/accounts", json={"name": "X", "account_type": "crypto"}, headers=H).status_code == 422

    lst = client.get("/api/v1/accounts", headers=H).json()
    mine = [x for x in lst if x["id"] == a["id"]]
    assert mine == [{"id": a["id"], "name": "Cash Desk DZD", "account_type": "bank", "currency": None}]

    ev = client.get("/api/v1/audit?page=1&size=500", headers=H).json()["items"]
    assert any(x["action"] == "account.updated" and x["entity_id"] == a["id"] for x in ev)
    assert client.get("/api/v1/audit/verify", headers=H).json()["ok"] is True


def test_account_delete_unused_and_blocked_when_imported(client, owner):
    H = owner["headers"]
    acct, prof = setup_account_profile(client, owner, "Unused Bank")
    ds = client.post("/api/v1/data-sources", json={"account_id": acct, "name": "Unused DS"}, headers=H)
    assert ds.status_code == 201, ds.text

    r = client.delete(f"/api/v1/accounts/{acct}", headers=H)
    assert r.status_code == 200, r.text
    assert r.json()["deleted"] is True and r.json()["deleted_profiles"] == 1

    assert all(x["id"] != acct for x in client.get("/api/v1/accounts", headers=H).json())
    assert all(p["id"] != prof for p in client.get("/api/v1/import-profiles", headers=H).json())
    assert all(s["id"] != ds.json()["id"] for s in client.get("/api/v1/data-sources", headers=H).json())
    ev = client.get("/api/v1/audit?page=1&size=500", headers=H).json()["items"]
    assert any(x["action"] == "account.deleted" and x["entity_id"] == acct for x in ev)

    # account with an imported batch is evidence and cannot be deleted
    acct2, prof2 = setup_account_profile(client, owner, "Used Bank")
    ref = f"DEL-{uuid.uuid4().hex[:8]}"
    csv_text = f"reference,amount,currency,type,date,fee,related_ref\n{ref},10.00,DZD,payment,2026-01-05,,\n"
    up = upload_csv(client, owner, prof2, acct2, csv_text, "used.csv")
    assert up.status_code == 201, up.text
    r = client.delete(f"/api/v1/accounts/{acct2}", headers=H)
    assert r.status_code == 409, r.text
    assert "cannot delete" in r.json()["detail"]
    assert any(x["id"] == acct2 for x in client.get("/api/v1/accounts", headers=H).json())
    # the profile of the referenced account is preserved
    assert any(p["id"] == prof2 for p in client.get("/api/v1/import-profiles", headers=H).json())
    assert client.get("/api/v1/audit/verify", headers=H).json()["ok"] is True


def test_account_mutations_rbac_and_cross_tenant(client, owner):
    H = owner["headers"]
    a = client.post("/api/v1/accounts", json={"name": "Guarded Account"}, headers=H).json()

    ro = make_user(client, owner, f"am-ro-{uuid.uuid4().hex[:6]}@test.local", "read_only")
    assert client.patch(f"/api/v1/accounts/{a['id']}", json={"name": "Hacked"},
                        headers=ro["headers"]).status_code == 403
    assert client.delete(f"/api/v1/accounts/{a['id']}", headers=ro["headers"]).status_code == 403

    # cross-tenant: other org cannot see, edit or delete the account
    r = client.post("/api/v1/auth/register", json={
        "org_name": f"Other Account Org {uuid.uuid4().hex[:6]}",
        "email": f"am-other-{uuid.uuid4().hex[:6]}@test.local",
        "password": "other-pass-123"})
    assert r.status_code == 201, r.text
    other = {"headers": {"Authorization": f"Bearer {r.json()['access_token']}"}}
    assert client.patch(f"/api/v1/accounts/{a['id']}", json={"name": "Hijack"},
                        headers=other["headers"]).status_code == 404
    assert client.delete(f"/api/v1/accounts/{a['id']}", headers=other["headers"]).status_code == 404
    assert client.get("/api/v1/accounts", headers=other["headers"]).json() == []

    mine = [x for x in client.get("/api/v1/accounts", headers=H).json() if x["id"] == a["id"]]
    assert mine and mine[0]["name"] == "Guarded Account"

    # restore the owner cookie session on the shared test client, then clean up
    client.post("/api/v1/auth/login", json={"email": "owner@test.local", "password": "owner-pass-123"})
    assert client.delete(f"/api/v1/accounts/{a['id']}", headers=H).status_code == 200
