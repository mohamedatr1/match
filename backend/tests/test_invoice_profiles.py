"""Invoice-style (facture) import flexibility: default currency (no currency
column), French date/separator formats, invoice/facture type aliases, and
invoice(payment) <-> bank_credit matching compatibility."""
import uuid
from pathlib import Path

from conftest import commit_import, make_user, setup_account_profile, upload_csv

HEADER = "reference,amount,currency,type,date,fee,related_ref\n"
SAMPLES = Path(__file__).resolve().parents[2] / "samples"


def test_facture_demo_scenario_end_to_end(client, owner):
    """The exact pair shipped for the demo (samples/demo_factures_clients.csv +
    samples/demo_releve_bancaire.csv) with the documented DZD profiles."""
    sfx = _suffix()
    fact_cfg = {
        "column_mapping": {"external_reference": "N° Facture", "amount": "Montant TTC",
                           "transaction_type": "Type", "transaction_date": "Date facture",
                           "related_reference": "Réf. liée"},
        "date_format": "%d/%m/%Y", "decimal_separator": ",", "thousands_separator": " ",
        "sign_convention": "SIGNED_AS_PROVIDED", "default_currency": "DZD",
        "csv_delimiter": ";", "encoding": "utf-8",
        "required_columns": ["external_reference", "amount", "transaction_date"],
    }
    bank_cfg = {
        "column_mapping": {"external_reference": "Référence", "amount": "Montant",
                           "transaction_type": "Type", "transaction_date": "Date opération",
                           "fee_amount": "Frais", "related_reference": "Réf. liée"},
        "date_format": "%d/%m/%Y", "decimal_separator": ",", "thousands_separator": " ",
        "sign_convention": "CREDIT_POSITIVE", "default_currency": "DZD",
        "csv_delimiter": ";", "encoding": "utf-8",
        "required_columns": ["external_reference", "amount", "transaction_date"],
    }
    H = owner["headers"]
    ids = {}
    for key, acct_name, cfg, fname in [
        ("fact", f"Factures clients {sfx}", fact_cfg, "demo_factures_clients.csv"),
        ("bank", f"Banque {sfx}", bank_cfg, "demo_releve_bancaire.csv"),
    ]:
        acct = client.post("/api/v1/accounts", json={"name": acct_name}, headers=H).json()["id"]
        prof = client.post("/api/v1/import-profiles", json={"account_id": acct, "name": f"{acct_name} CSV",
                                                            "version": 1, "config": cfg}, headers=H)
        assert prof.status_code == 201, prof.text
        data = (SAMPLES / fname).read_bytes()
        up = client.post("/api/v1/imports", headers=H, data={"profile_id": prof.json()["id"], "account_id": acct},
                         files={"file": (fname, data, "text/csv")})
        assert up.status_code == 201, up.text
        assert up.json()["valid_rows"] == up.json()["total_rows"], up.json()
        assert up.json()["invalid_rows"] == 0
        ids[key] = up.json()["id"]
        commit_import(client, owner, ids[key])
    rule = client.post("/api/v1/rules", json={"name": f"facture-demo-{sfx}", "version": 1,
                                              "config": {"allow_unscoped_exact_sum": True}}, headers=H).json()
    run = client.post("/api/v1/runs", json={"rule_id": rule["id"], "left_batch_ids": [ids["fact"]],
                                            "right_batch_ids": [ids["bank"]]}, headers=H)
    assert run.status_code == 201, run.text
    run = run.json()
    ct = run["control_totals"]
    assert ct["left_totals_by_currency"] == {"DZD": "33270.25"}
    assert ct["right_totals_by_currency"] == {"DZD": "24695.75"}
    assert ct["residual_by_currency"] == {"DZD": "8574.50"}
    assert (ct["confirmed_left_count"], ct["confirmed_right_count"]) == (1, 1)
    assert (ct["pending_left_count"], ct["pending_right_count"]) == (6, 6)
    assert (ct["ambiguous_left_count"], ct["ambiguous_right_count"]) == (1, 2)
    assert (ct["unmatched_left_count"], ct["unmatched_right_count"]) == (3, 1)
    ms = client.get(f"/api/v1/runs/{run['id']}/matches?size=500", headers=H).json()["items"]
    classes = {(m["classification"], m["status"]) for m in ms}
    assert ("EXACT_1_1", "CONFIRMED") in classes
    for cls in ("FEE_ADJUSTED", "SUGGESTED_UNIQUE_AMOUNT", "PARTIAL_SETTLEMENT_1_N",
                "AGGREGATED_SETTLEMENT_N_1", "REFUND_LINKED"):
        assert (cls, "SUGGESTED") in classes, (cls, classes)
    assert ("AMBIGUOUS", "AMBIGUOUS") in classes
    exc_types = sorted(e["type"] for e in client.get(f"/api/v1/runs/{run['id']}/exceptions?size=500", headers=H).json()["items"])
    assert exc_types.count("UNMATCHED_LEFT") == 3 and exc_types.count("UNMATCHED_RIGHT") == 1
    assert "AMBIGUOUS_MATCH" in exc_types and "AMOUNT_DISCREPANCY" in exc_types
    # reviewer confirms every suggestion; ambiguous needs an explicit single selection
    reviewer = make_user(client, owner, f"fd-rev-{sfx}@test.local", "reviewer")
    RH = reviewer["headers"]
    for m in ms:
        if m["status"] == "SUGGESTED":
            rr = client.post(f"/api/v1/matches/{m['id']}/confirm", json={"reason": "facture demo"}, headers=RH)
            assert rr.status_code == 200, (m["classification"], rr.text)
        elif m["status"] == "AMBIGUOUS":
            assert client.post(f"/api/v1/matches/{m['id']}/confirm", json={}, headers=RH).status_code == 422
            left_id = [x["transaction_id"] for x in m["members"] if x["side"] == "left"][0]
            right_id = [x["transaction_id"] for x in m["members"] if x["side"] == "right"][0]
            ok = client.post(f"/api/v1/matches/{m['id']}/confirm",
                             json={"selected_left_ids": [left_id], "selected_right_ids": [right_id],
                                   "reason": "selected first transfer"}, headers=RH)
            assert ok.status_code == 200, ok.text
    ct2 = client.get(f"/api/v1/runs/{run['id']}", headers=H).json()["control_totals"]
    assert (ct2["confirmed_left_count"], ct2["confirmed_right_count"]) == (8, 8)
    assert ct2["pending_left_count"] == 0 and ct2["pending_right_count"] == 0
    assert (ct2["ambiguous_left_count"], ct2["ambiguous_right_count"]) == (0, 1)
    assert (ct2["unmatched_left_count"], ct2["unmatched_right_count"]) == (3, 1)
    assert ct2["confirmed_left_amounts_by_currency"] == {"DZD": "28770.75"}
    assert ct2["confirmed_right_amounts_by_currency"] == {"DZD": "22340.75"}
    # conservation invariant
    for side in ("left", "right"):
        total = (ct2[f"confirmed_{side}_count"] + ct2[f"pending_{side}_count"] +
                 ct2[f"ambiguous_{side}_count"] + ct2[f"unmatched_{side}_count"])
        assert total == ct2[f"{side}_count"]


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
