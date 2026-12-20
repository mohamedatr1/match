"""Invoice-style (facture) import flexibility: default currency (no currency
column), French date/separator formats, invoice/facture type aliases, and
invoice(payment) <-> bank_credit matching compatibility."""
import uuid

from conftest import commit_import, setup_account_profile, upload_csv

HEADER = "reference,amount,currency,type,date,fee,related_ref\n"


def _suffix():
    return uuid.uuid4().hex[:6]


def test_facture_profile_default_currency_locale_formats(client, owner):
    sfx = _suffix()
    acct = client.post("/api/v1/accounts", json={"name": f"Factures {sfx}"}, headers=owner["headers"]).json()["id"]
    cfg = {
        "column_mapping": {"external_reference": "N° Facture", "amount": "Montant TTC",
                           "transaction_type": "Type", "transaction_date": "Date"},
        "date_format": "%d/%m/%Y", "decimal_separator": ",", "thousands_separator": " ",
        "sign_convention": "SIGNED_AS_PROVIDED", "default_currency": "MAD",
        "required_columns": ["external_reference", "amount", "transaction_date"],
    }
    prof = client.post("/api/v1/import-profiles", json={"account_id": acct, "name": f"Factures MAD {sfx}",
                                                        "version": 1, "config": cfg}, headers=owner["headers"])
    assert prof.status_code == 201, prof.text
    csv_text = ('N° Facture,Montant TTC,Type,Date\n'
                f'FA-{sfx}-1,"1 234,56",Facture,05/03/2026\n'
                f'FA-{sfx}-2,"-50,00",Avoir,06/03/2026\n')
    r = upload_csv(client, owner, prof.json()["id"], acct, csv_text, "factures.csv")
    assert r.status_code == 201, r.text
    rows = client.get(f"/api/v1/imports/{r.json()['id']}/rows", headers=owner["headers"]).json()["items"]
    assert rows and all(x["is_valid"] for x in rows), rows
    # original raw text preserved as evidence
    assert any(x["raw"].get("Montant TTC") == "1 234,56" for x in rows)
    commit_import(client, owner, r.json()["id"])
    txns = client.get(f"/api/v1/transactions?q_text=FA-{sfx}&size=50", headers=owner["headers"]).json()["items"]
    by = {t["external_reference"]: t for t in txns}
    assert by[f"FA-{sfx}-1"]["signed_amount"] == "1234.56"
    assert by[f"FA-{sfx}-1"]["currency"] == "MAD"
    assert by[f"FA-{sfx}-1"]["transaction_type"] == "payment"
    assert by[f"FA-{sfx}-2"]["signed_amount"] == "-50.00"
    assert by[f"FA-{sfx}-2"]["transaction_type"] == "refund"


def test_profile_without_currency_mapping_or_default_rejected(client, owner):
    sfx = _suffix()
    acct = client.post("/api/v1/accounts", json={"name": f"NoCur {sfx}"}, headers=owner["headers"]).json()["id"]
    cfg = {"column_mapping": {"external_reference": "reference", "amount": "amount", "transaction_date": "date"},
           "date_format": "%Y-%m-%d", "decimal_separator": ".", "thousands_separator": ","}
    r = client.post("/api/v1/import-profiles", json={"account_id": acct, "name": f"Bad {sfx}", "version": 1, "config": cfg},
                    headers=owner["headers"])
    assert r.status_code == 422, r.text
    # invalid default_currency rejected too
    cfg["default_currency"] = "US"
    r2 = client.post("/api/v1/import-profiles", json={"account_id": acct, "name": f"Bad2 {sfx}", "version": 1, "config": cfg},
                     headers=owner["headers"])
    assert r2.status_code == 422, r2.text


def test_semicolon_cp1252_french_csv_profile(client, owner):
    """French Excel CSV: semicolon delimiter, Windows-1252 accents, comma
    decimals, space thousands, dd/mm/yyyy dates, EUR default currency."""
    sfx = _suffix()
    acct = client.post("/api/v1/accounts", json={"name": f"FR {sfx}"}, headers=owner["headers"]).json()["id"]
    cfg = {
        "column_mapping": {"external_reference": "N° Facture", "amount": "Total TTC",
                           "transaction_type": "Type", "transaction_date": "Date",
                           "related_reference": "Réf. avoir"},
        "date_format": "%d/%m/%Y", "decimal_separator": ",", "thousands_separator": " ",
        "sign_convention": "SIGNED_AS_PROVIDED", "default_currency": "EUR",
        "csv_delimiter": ";", "encoding": "cp1252",
        "required_columns": ["external_reference", "amount", "transaction_date"],
    }
    prof = client.post("/api/v1/import-profiles", json={"account_id": acct, "name": f"FR {sfx}",
                                                        "version": 1, "config": cfg}, headers=owner["headers"])
    assert prof.status_code == 201, prof.text
    csv_text = ("N° Facture;Total TTC;Type;Date;Réf. avoir\r\n"
                f"FR-{sfx}-1;1 200,50;Facture;05/03/2026;\r\n"
                f"FR-{sfx}-2;-80,00;Avoir;06/03/2026;FR-{sfx}-1\r\n")
    data = csv_text.encode("cp1252")
    r = client.post("/api/v1/imports", headers=owner["headers"],
                    data={"profile_id": prof.json()["id"], "account_id": acct},
                    files={"file": ("factures_fr.csv", data, "text/csv")})
    assert r.status_code == 201, r.text
    rows = client.get(f"/api/v1/imports/{r.json()['id']}/rows", headers=owner["headers"]).json()["items"]
    assert rows and all(x["is_valid"] for x in rows), rows
    commit_import(client, owner, r.json()["id"])
    txns = client.get(f"/api/v1/transactions?q_text=FR-{sfx}&size=50", headers=owner["headers"]).json()["items"]
    by = {t["external_reference"]: t for t in txns}
    assert by[f"FR-{sfx}-1"]["signed_amount"] == "1200.50" and by[f"FR-{sfx}-1"]["currency"] == "EUR"
    assert by[f"FR-{sfx}-2"]["signed_amount"] == "-80.00" and by[f"FR-{sfx}-2"]["transaction_type"] == "refund"
    assert by[f"FR-{sfx}-2"]["related_reference"] == f"FR-{sfx}-1"

    # same bytes with a default (utf-8) profile are rejected explicitly, never guessed
    prof2 = client.post("/api/v1/import-profiles", json={"account_id": acct, "name": f"FRdefault {sfx}", "version": 1,
                                                         "config": {**cfg, "encoding": "utf-8", "csv_delimiter": ","}},
                        headers=owner["headers"]).json()
    bad = client.post("/api/v1/imports", headers=owner["headers"],
                      data={"profile_id": prof2["id"], "account_id": acct},
                      files={"file": ("factures_fr2.csv", data, "text/csv")})
    assert bad.status_code == 422, bad.text


def test_refund_linked_suggestion_confirms_with_exact_inverse(client, owner):
    """Invoice +3200 vs bank 'Avoir' (refund) -3200 linked by reference:
    engine suggests REFUND_LINKED; confirming must validate the inverse-effect
    equation (left + right == 0) and release a confirmed allocation pair."""
    sfx = _suffix()
    la, lp = setup_account_profile(client, owner, f"RL-L{sfx}")
    ra, rp = setup_account_profile(client, owner, f"RL-R{sfx}")
    lb = upload_csv(client, owner, lp, la, HEADER + f"FAC-{sfx},3200.00,EUR,payment,2026-03-22,,\n").json()["id"]
    rb = upload_csv(client, owner, rp, ra, HEADER + f"AV-{sfx},-3200.00,EUR,refund,2026-03-28,,FAC-{sfx}\n").json()["id"]
    commit_import(client, owner, lb); commit_import(client, owner, rb)
    rule = client.post("/api/v1/rules", json={"name": f"rl-{sfx}", "version": 1, "config": {}},
                       headers=owner["headers"]).json()
    run = client.post("/api/v1/runs", json={"rule_id": rule["id"], "left_batch_ids": [lb], "right_batch_ids": [rb]},
                      headers=owner["headers"]).json()
    ms = client.get(f"/api/v1/runs/{run['id']}/matches?size=200", headers=owner["headers"]).json()["items"]
    g = [m for m in ms if m["classification"] == "REFUND_LINKED"]
    assert g and g[0]["status"] == "SUGGESTED", ms
    from conftest import make_user
    reviewer = make_user(client, owner, f"rl-rev-{sfx}@test.local", "reviewer")
    r = client.post(f"/api/v1/matches/{g[0]['id']}/confirm", json={"reason": "credit note verified"}, headers=reviewer["headers"])
    assert r.status_code == 200, r.text
    ct = client.get(f"/api/v1/runs/{run['id']}", headers=owner["headers"]).json()["control_totals"]
    assert ct["confirmed_left_count"] == 1 and ct["confirmed_right_count"] == 1
    assert ct["confirmed_left_amounts_by_currency"] == {"EUR": "3200.00"}
    assert ct["confirmed_right_amounts_by_currency"] == {"EUR": "-3200.00"}
    # a mismatched selection on a non-linked suggestion must still be rejected
    la2, lp2 = setup_account_profile(client, owner, f"RL-L2{sfx}")
    ra2, rp2 = setup_account_profile(client, owner, f"RL-R2{sfx}")
    lb2 = upload_csv(client, owner, lp2, la2, HEADER + f"X-{sfx},100.00,EUR,payment,2026-03-22,,\n").json()["id"]
    rb2 = upload_csv(client, owner, rp2, ra2, HEADER + f"X-{sfx},-100.00,EUR,bank_credit,2026-03-22,,\n").json()["id"]
    commit_import(client, owner, lb2); commit_import(client, owner, rb2)
    rule2 = client.post("/api/v1/rules", json={"name": f"rl2-{sfx}", "version": 1, "config": {}},
                        headers=owner["headers"]).json()
    run2 = client.post("/api/v1/runs", json={"rule_id": rule2["id"], "left_batch_ids": [lb2], "right_batch_ids": [rb2]},
                       headers=owner["headers"]).json()
    ct2 = run2["control_totals"]
    assert ct2["confirmed_left_count"] == 0  # opposite sign -> never an exact match


def test_invoice_payment_matches_bank_credit(client, owner):
    sfx = _suffix()
    la, lp = setup_account_profile(client, owner, f"InvL {sfx}")
    ra, rp = setup_account_profile(client, owner, f"InvR {sfx}")
    lb = upload_csv(client, owner, lp, la, HEADER + f"FB-{sfx},250.00,EUR,payment,2026-03-01,,\n").json()["id"]
    rb = upload_csv(client, owner, rp, ra, HEADER + f"FB-{sfx},250.00,EUR,bank_credit,2026-03-02,,\n").json()["id"]
    commit_import(client, owner, lb); commit_import(client, owner, rb)
    rule = client.post("/api/v1/rules", json={"name": f"inv-bank-{sfx}", "version": 1, "config": {}},
                       headers=owner["headers"]).json()
    run = client.post("/api/v1/runs", json={"rule_id": rule["id"], "left_batch_ids": [lb], "right_batch_ids": [rb]},
                      headers=owner["headers"]).json()
    ms = client.get(f"/api/v1/runs/{run['id']}/matches?size=200", headers=owner["headers"]).json()["items"]
    assert any(m["classification"] == "EXACT_1_1" and m["status"] == "CONFIRMED" for m in ms), ms
    assert run["control_totals"]["confirmed_left_count"] == 1
