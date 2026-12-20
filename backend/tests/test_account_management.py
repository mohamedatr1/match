"""Account & import-profile editing and deletion.

Covers PATCH/DELETE for /api/v1/accounts and /api/v1/import-profiles:
validation, audit events, hard delete when unused, soft delete (hidden from
active lists, unusable for new imports) when imported evidence exists,
profile updates applying to subsequent imports, RBAC and tenant isolation.
"""
import uuid

from conftest import commit_import, make_user, setup_account_profile, upload_csv

CSV_HEADER = "reference,amount,currency,type,date,fee,related_ref\n"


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


def test_account_delete_unused_hard_and_used_soft(client, owner):
    H = owner["headers"]
    # unused account: hard delete, profiles/data sources removed too
    acct, prof = setup_account_profile(client, owner, "Unused Bank")
    ds = client.post("/api/v1/data-sources", json={"account_id": acct, "name": "Unused DS"}, headers=H)
    assert ds.status_code == 201, ds.text

    r = client.delete(f"/api/v1/accounts/{acct}", headers=H)
    assert r.status_code == 200, r.text
    assert r.json()["deleted"] is True and r.json()["soft_deleted"] is False
    assert r.json()["deleted_profiles"] == 1
    assert all(x["id"] != acct for x in client.get("/api/v1/accounts", headers=H).json())
    assert all(p["id"] != prof for p in client.get("/api/v1/import-profiles", headers=H).json())
    assert all(s["id"] != ds.json()["id"] for s in client.get("/api/v1/data-sources", headers=H).json())
    ev = client.get("/api/v1/audit?page=1&size=500", headers=H).json()["items"]
    assert any(x["action"] == "account.deleted" and x["entity_id"] == acct for x in ev)

    # account with imported (committed) batch: soft delete hides it and its
    # profile from active lists but keeps batches/transactions/audit intact
    acct2, prof2 = setup_account_profile(client, owner, "Used Bank")
    ref = f"DEL-{uuid.uuid4().hex[:8]}"
    csv_text = f"{CSV_HEADER}{ref},10.00,DZD,payment,2026-01-05,,\n"
    up = upload_csv(client, owner, prof2, acct2, csv_text, "used.csv")
    assert up.status_code == 201, up.text
    commit_import(client, owner, up.json()["id"])
    r = client.delete(f"/api/v1/accounts/{acct2}", headers=H)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["deleted"] is True and body["soft_deleted"] is True
    assert body["referenced_batches"] == 1 and body["deleted_profiles"] == 1

    assert all(x["id"] != acct2 for x in client.get("/api/v1/accounts", headers=H).json())
    assert all(p["id"] != prof2 for p in client.get("/api/v1/import-profiles", headers=H).json())
    # evidence preserved
    batches = client.get("/api/v1/imports?size=200", headers=H).json()["items"]
    assert any(b["id"] == up.json()["id"] for b in batches)
    txns = client.get("/api/v1/transactions?page=1&size=100", headers=H).json()["items"]
    assert any(t["external_reference"] == ref for t in txns)
    # deleted account/profile cannot be used for new work
    assert upload_csv(client, owner, prof2, acct2, csv_text + ref + "2,1.00,DZD,payment,2026-01-06,,\n",
                      "again.csv").status_code == 404
    assert client.post("/api/v1/import-profiles", json={
        "account_id": acct2, "name": "Nope", "version": 1,
        "config": {"column_mapping": {"external_reference": "r", "amount": "a", "transaction_date": "d"},
                   "default_currency": "DZD"}}, headers=H).status_code == 404
    # deleting again is 404
    assert client.delete(f"/api/v1/accounts/{acct2}", headers=H).status_code == 404
    ev = client.get("/api/v1/audit?page=1&size=500", headers=H).json()["items"]
    assert any(x["action"] == "account.deleted" and x["entity_id"] == acct2 for x in ev)
    assert client.get("/api/v1/audit/verify", headers=H).json()["ok"] is True


def test_profile_update_applies_new_settings(client, owner):
    H = owner["headers"]
    acct = client.post("/api/v1/accounts", json={"name": f"Factures Edit {uuid.uuid4().hex[:6]}"},
                       headers=H).json()["id"]
    cfg = {
        "column_mapping": {"external_reference": "reference", "amount": "amount", "currency": "currency",
                           "transaction_type": "type", "transaction_date": "date",
                           "fee_amount": "fee", "related_reference": "related_ref"},
        "date_format": "%Y-%m-%d", "decimal_separator": ".", "thousands_separator": ",",
        "sign_convention": "SIGNED_AS_PROVIDED",
        "required_columns": ["external_reference", "amount", "currency", "transaction_date"],
    }
    p = client.post("/api/v1/import-profiles", json={"account_id": acct, "name": "Facture CSV", "version": 1,
                                                     "config": cfg}, headers=H)
    assert p.status_code == 201, p.text
    pid = p.json()["id"]

    # replace every setting: name, French locale, default currency DZD, semicolon
    cfg2 = {
        "column_mapping": {"external_reference": "N° Facture", "amount": "Montant TTC",
                           "transaction_type": "Type", "transaction_date": "Date facture",
                           "related_reference": "Réf. liée"},
        "date_format": "%d/%m/%Y", "decimal_separator": ",", "thousands_separator": " ",
        "sign_convention": "SIGNED_AS_PROVIDED", "default_currency": "DZD",
        "csv_delimiter": ";", "encoding": "utf-8",
        "required_columns": ["external_reference", "amount", "transaction_date"],
    }
    r = client.patch(f"/api/v1/import-profiles/{pid}",
                     json={"name": "Factures clients DZD", "version": 2, "config": cfg2}, headers=H)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["name"] == "Factures clients DZD" and out["version"] == 2
    assert out["config"]["default_currency"] == "DZD"
    assert out["config"]["csv_delimiter"] == ";"
    assert out["config"]["column_mapping"]["external_reference"] == "N° Facture"
    assert out["config"]["date_format"] == "%d/%m/%Y"

    listed = [x for x in client.get("/api/v1/import-profiles", headers=H).json() if x["id"] == pid]
    assert listed and listed[0]["config"]["column_mapping"]["external_reference"] == "N° Facture"

    # new settings are actually used by the next import
    ref = f"PROF-{uuid.uuid4().hex[:8]}"
    csv_text = f"N° Facture;Montant TTC;Date facture;Type;Réf. liée\n{ref};1 250,50;15/03/2026;Facture;\n"
    up = client.post("/api/v1/imports", headers=H, data={"profile_id": pid, "account_id": acct},
                     files={"file": ("factures.csv", csv_text.encode("utf-8"), "text/csv")})
    assert up.status_code == 201, up.text
    assert up.json()["valid_rows"] == 1 and up.json()["invalid_rows"] == 0
    assert up.json()["control_total_by_currency"] == {"DZD": "1250.50"}

    # invalid updates rejected
    assert client.patch(f"/api/v1/import-profiles/{pid}",
                        json={"config": {"column_mapping": {"external_reference": "x"},
                                         "default_currency": "DZD"}}, headers=H).status_code == 422
    assert client.patch(f"/api/v1/import-profiles/{pid}",
                        json={"config": {**cfg2, "sign_convention": "MAGIC"}}, headers=H).status_code == 422
    assert client.patch(f"/api/v1/import-profiles/{pid}", json={"name": "  "}, headers=H).status_code == 422
    assert client.patch(f"/api/v1/import-profiles/{pid}", json={"version": 0}, headers=H).status_code == 422

    # name+version uniqueness on update
    other = client.post("/api/v1/import-profiles", json={"account_id": acct, "name": "Other CSV", "version": 1,
                                                         "config": cfg}, headers=H)
    assert other.status_code == 201, other.text
    clash = client.patch(f"/api/v1/import-profiles/{other.json()['id']}",
                         json={"name": "Factures clients DZD", "version": 2}, headers=H)
    assert clash.status_code == 409, clash.text

    ev = client.get("/api/v1/audit?page=1&size=500", headers=H).json()["items"]
    assert any(x["action"] == "import_profile.updated" and x["entity_id"] == pid for x in ev)
    assert client.get("/api/v1/audit/verify", headers=H).json()["ok"] is True


def test_profile_delete_unused_and_referenced(client, owner):
    H = owner["headers"]
    # unused profile: hard delete, account remains
    acct, prof = setup_account_profile(client, owner, "Delete Profile Bank")
    r = client.delete(f"/api/v1/import-profiles/{prof}", headers=H)
    assert r.status_code == 200, r.text
    assert r.json()["deleted"] is True and r.json()["soft_deleted"] is False
    assert all(p["id"] != prof for p in client.get("/api/v1/import-profiles", headers=H).json())
    assert any(a["id"] == acct for a in client.get("/api/v1/accounts", headers=H).json())
    assert client.delete(f"/api/v1/import-profiles/{prof}", headers=H).status_code == 404

    # profile referenced by a batch: soft delete, hidden, new imports rejected
    acct2, prof2 = setup_account_profile(client, owner, "Used Profile Bank")
    ref = f"PDEL-{uuid.uuid4().hex[:8]}"
    up = upload_csv(client, owner, prof2, acct2,
                    f"{CSV_HEADER}{ref},20.00,DZD,payment,2026-01-05,,\n", "pdel.csv")
    assert up.status_code == 201, up.text
    r = client.delete(f"/api/v1/import-profiles/{prof2}", headers=H)
    assert r.status_code == 200, r.text
    assert r.json()["soft_deleted"] is True and r.json()["referenced_batches"] == 1
    assert all(p["id"] != prof2 for p in client.get("/api/v1/import-profiles", headers=H).json())
    assert any(a["id"] == acct2 for a in client.get("/api/v1/accounts", headers=H).json())
    batches = client.get("/api/v1/imports?size=200", headers=H).json()["items"]
    assert any(b["id"] == up.json()["id"] for b in batches)
    again = upload_csv(client, owner, prof2, acct2,
                       f"{CSV_HEADER}{ref}X,1.00,DZD,payment,2026-01-06,,\n", "pdel2.csv")
    assert again.status_code == 404
    ev = client.get("/api/v1/audit?page=1&size=500", headers=H).json()["items"]
    assert any(x["action"] == "import_profile.deleted" and x["entity_id"] == prof for x in ev)
    assert any(x["action"] == "import_profile.deleted" and x["entity_id"] == prof2 for x in ev)
    assert client.get("/api/v1/audit/verify", headers=H).json()["ok"] is True


def test_account_mutations_rbac_and_cross_tenant(client, owner):
    H = owner["headers"]
    a = client.post("/api/v1/accounts", json={"name": "Guarded Account"}, headers=H).json()
    acct, prof = setup_account_profile(client, owner, "Guarded Profile")

    ro = make_user(client, owner, f"am-ro-{uuid.uuid4().hex[:6]}@test.local", "read_only")
    assert client.patch(f"/api/v1/accounts/{a['id']}", json={"name": "Hacked"},
                        headers=ro["headers"]).status_code == 403
    assert client.delete(f"/api/v1/accounts/{a['id']}", headers=ro["headers"]).status_code == 403
    assert client.patch(f"/api/v1/import-profiles/{prof}", json={"name": "Hacked"},
                        headers=ro["headers"]).status_code == 403
    assert client.delete(f"/api/v1/import-profiles/{prof}", headers=ro["headers"]).status_code == 403

    # cross-tenant: other org cannot see, edit or delete master data
    r = client.post("/api/v1/auth/register", json={
        "org_name": f"Other Account Org {uuid.uuid4().hex[:6]}",
        "email": f"am-other-{uuid.uuid4().hex[:6]}@test.local",
        "password": "other-pass-123"})
    assert r.status_code == 201, r.text
    other = {"headers": {"Authorization": f"Bearer {r.json()['access_token']}"}}
    assert client.patch(f"/api/v1/accounts/{a['id']}", json={"name": "Hijack"},
                        headers=other["headers"]).status_code == 404
    assert client.delete(f"/api/v1/accounts/{a['id']}", headers=other["headers"]).status_code == 404
    assert client.patch(f"/api/v1/import-profiles/{prof}", json={"name": "Hijack"},
                        headers=other["headers"]).status_code == 404
    assert client.delete(f"/api/v1/import-profiles/{prof}", headers=other["headers"]).status_code == 404
    assert client.get("/api/v1/accounts", headers=other["headers"]).json() == []
    assert client.get("/api/v1/import-profiles", headers=other["headers"]).json() == []

    mine = [x for x in client.get("/api/v1/accounts", headers=H).json() if x["id"] == a["id"]]
    assert mine and mine[0]["name"] == "Guarded Account"
    my_profiles = [x for x in client.get("/api/v1/import-profiles", headers=H).json() if x["id"] == prof]
    assert my_profiles and my_profiles[0]["name"] != "Hacked"

    # restore the owner cookie session on the shared test client, then clean up
    client.post("/api/v1/auth/login", json={"email": "owner@test.local", "password": "owner-pass-123"})
    assert client.delete(f"/api/v1/accounts/{a['id']}", headers=H).status_code == 200
    assert client.delete(f"/api/v1/accounts/{acct}", headers=H).status_code == 200
