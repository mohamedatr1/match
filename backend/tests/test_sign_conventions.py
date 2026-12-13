"""Sign conventions + canonical direction (§2): opposite-direction records must
never fee-match or refund-link; explicit profile conventions transform sources
into one canonical meaning (in + / out −) with preserved evidence."""
import uuid
from conftest import PROFILE_CFG, commit_import

HEADER = "reference,amount,currency,type,date,fee,related_ref,dir\n"
HEADER7 = "reference,amount,currency,type,date,fee,related_ref\n"


def _profile(client, owner, name, extra_cfg=None, header_note=None):
    cfg = dict(PROFILE_CFG)
    cfg["column_mapping"] = dict(PROFILE_CFG["column_mapping"], direction="dir")
    if extra_cfg:
        cfg.update(extra_cfg)
    a = client.post("/api/v1/accounts", json={"name": name}, headers=owner["headers"]).json()
    p = client.post("/api/v1/import-profiles", json={"account_id": a["id"], "name": name, "version": 1, "config": cfg},
                    headers=owner["headers"])
    assert p.status_code == 201, p.text
    return a["id"], p.json()["id"]


def _import(client, auth, acct, prof, csv_text, fn):
    r = client.post("/api/v1/imports", headers=auth["headers"], data={"profile_id": prof, "account_id": acct},
                    files={"file": (fn, csv_text.encode(), "text/csv")})
    assert r.status_code == 201, r.text
    return r.json()


def _run(client, owner, left_csv, right_csv, tag, left_cfg=None, right_cfg=None, header=HEADER):
    la, lp = _profile(client, owner, f"S-L{tag}", left_cfg)
    ra, rp = _profile(client, owner, f"S-R{tag}", right_cfg)
    lb = _import(client, owner, la, lp, header + left_csv, f"{tag}L.csv")["id"]
    rb = _import(client, owner, ra, rp, header + right_csv, f"{tag}R.csv")["id"]
    commit_import(client, owner, lb); commit_import(client, owner, rb)
    rule = client.post("/api/v1/rules", json={"name": f"sign-{tag}", "version": 1, "config": {}}, headers=owner["headers"]).json()
    run = client.post("/api/v1/runs", json={"rule_id": rule["id"], "left_batch_ids": [lb], "right_batch_ids": [rb]}, headers=owner["headers"]).json()
    ms = client.get(f"/api/v1/runs/{run['id']}/matches?size=500", headers=owner["headers"]).json()["items"]
    return run, ms


def test_valid_fee_adjusted_same_direction(client, owner):
    # +100 payment vs +97.50 net settlement + 2.50 fee (both canonical credit)
    run, ms = _run(client, owner,
                   "P1,100.00,USD,payment,2026-01-05,,,\n",
                   "P1,97.50,USD,settlement,2026-01-06,2.50,,\n", "V1")
    fee = [m for m in ms if m["classification"] == "FEE_ADJUSTED"]
    assert fee and fee[0]["evidence"]["equation"] == "100.00 == 97.50 + 2.50 (same-direction signed)", fee


def test_opposite_direction_fee_never_matches(client, owner):
    # +100 vs −97.50 with 2.50 fee: abs() would match; canonical direction must not.
    run, ms = _run(client, owner,
                   "P2,100.00,USD,payment,2026-01-05,,,\n",
                   "P2,-97.50,USD,settlement,2026-01-06,2.50,,\n", "V2")
    assert not [m for m in ms if m["classification"] == "FEE_ADJUSTED"], ms
    ct = run["control_totals"]
    assert ct["confirmed_left_count"] == 0 and ct["unmatched_left_count"] == 1 and ct["unmatched_right_count"] == 1


def test_credit_positive_and_debit_positive_profiles(client, owner):
    # Bank CREDIT_POSITIVE: -30.00 is money out -> canonical debit (-30). Identity transform.
    acct, prof = _profile(client, owner, "BankCr", {"sign_convention": "CREDIT_POSITIVE"})
    imp = _import(client, owner, acct, prof, HEADER + "BC1,-30.00,USD,bank_debit,2026-01-05,,,\nBC2,80.00,USD,bank_credit,2026-01-05,,,\n", "bankcr.csv")
    commit_import(client, owner, imp["id"])
    txns = client.get("/api/v1/transactions?q_text=BC", headers=owner["headers"]).json()["items"]
    by_ref = {t["external_reference"]: t for t in txns}
    assert by_ref["BC1"]["signed_amount"] == "-30.00" and by_ref["BC1"]["direction"] == "debit"
    assert by_ref["BC2"]["signed_amount"] == "80.00" and by_ref["BC2"]["direction"] == "credit"
    # Bank DEBIT_POSITIVE: +30 means money out -> canonical -30 (debit)
    acct2, prof2 = _profile(client, owner, "BankDr", {"sign_convention": "DEBIT_POSITIVE"})
    imp2 = _import(client, owner, acct2, prof2, HEADER + "BD1,30.00,USD,bank_debit,2026-01-05,,,\nBD2,-80.00,USD,bank_credit,2026-01-05,,,\n", "bankdr.csv")
    commit_import(client, owner, imp2["id"])
    txns2 = client.get("/api/v1/transactions?q_text=BD", headers=owner["headers"]).json()["items"]
    by2 = {t["external_reference"]: t for t in txns2}
    assert by2["BD1"]["signed_amount"] == "-30.00" and by2["BD1"]["direction"] == "debit"
    assert by2["BD2"]["signed_amount"] == "80.00"
    # evidence preserved on detail
    d = client.get(f"/api/v1/transactions/{by2['BD1']['id']}", headers=owner["headers"]).json()
    ev = d["source_record"]["raw"]
    assert ev["amount"] == "30.00"


def test_absolute_with_direction_valid_and_missing(client, owner):
    cfg = {"sign_convention": "ABSOLUTE_WITH_DIRECTION", "direction_field": "dir"}
    # valid: absolute 97.50 credit + fee -> canonical +97.50 -> fee match vs +100
    run, ms = _run(client, owner,
                   "PA,100.00,USD,payment,2026-01-05,,,\n",
                   "PA,97.50,USD,settlement,2026-01-06,2.50,,credit\n", "V3", right_cfg=cfg)
    assert [m for m in ms if m["classification"] == "FEE_ADJUSTED"], ms
    # missing direction value -> row invalid, preserved, explains why
    acct, prof = _profile(client, owner, "AbsBank", cfg)
    imp = _import(client, owner, acct, prof, HEADER + "AB1,10.00,USD,payment,2026-01-05,,,\nAB2,10.00,USD,payment,2026-01-05,,,XYZ\n", "abs.csv")
    rows = client.get(f"/api/v1/imports/{imp['id']}/rows", headers=owner["headers"]).json()["items"]
    assert len(rows) == 2 and all(not r["is_valid"] for r in rows)
    assert "direction" in str(rows[0]["validation_errors"]).lower()
    assert rows[0]["raw"]["amount"] == "10.00"  # evidence preserved
    # profile without direction_field is rejected at creation
    bad = _profile_bad(client, owner)
    assert bad == 422


def _profile_bad(client, owner):
    a = client.post("/api/v1/accounts", json={"name": "BadAbs"}, headers=owner["headers"]).json()
    cfg = dict(PROFILE_CFG)
    cfg["sign_convention"] = "ABSOLUTE_WITH_DIRECTION"
    r = client.post("/api/v1/import-profiles", json={"account_id": a["id"], "name": "BadAbs", "version": 1, "config": cfg},
                    headers=owner["headers"])
    return r.status_code


def test_source_specific_mapping_and_immutable_history(client, owner):
    cfg = {"sign_convention": "SOURCE_SPECIFIC_MAPPING",
           "source_sign_mapping": {"payment": 1, "settlement": -1}}
    acct, prof = _profile(client, owner, "ProvMap", cfg)
    imp = _import(client, owner, acct, prof, HEADER + "PM1,97.50,USD,settlement,2026-01-05,,,\n", "provmap.csv")
    commit_import(client, owner, imp["id"])
    txns = client.get("/api/v1/transactions?q_text=PM1", headers=owner["headers"]).json()["items"]
    assert txns[0]["signed_amount"] == "-97.50"  # provider positive payout normalised to money-out
    # a later profile version must not change already-imported semantics
    cfg2 = dict(cfg); cfg2["source_sign_mapping"] = {"payment": 1, "settlement": 1}
    a2 = client.post("/api/v1/accounts", json={"name": "ProvMap2"}, headers=owner["headers"]).json()
    client.post("/api/v1/import-profiles", json={"account_id": a2["id"], "name": "ProvMap2", "version": 2, "config": cfg2},
                headers=owner["headers"])
    again = client.get(f"/api/v1/transactions/{txns[0]['id']}", headers=owner["headers"]).json()
    assert again["signed_amount"] == "-97.50"


def test_refund_requires_opposite_direction(client, owner):
    # valid refund: +50 original, -50 refund linked
    run, ms = _run(client, owner,
                   "O1,50.00,USD,payment,2026-01-05,,,\n",
                   "RF1,-50.00,USD,refund,2026-01-07,,O1,\n", "V4")
    assert any(m["classification"] == "REFUND_LINKED" for m in ms), ms
    # same-sign "refund" (+50) must NOT link
    run2, ms2 = _run(client, owner,
                     "O2,50.00,USD,payment,2026-01-05,,,\n",
                     "RF2,50.00,USD,refund,2026-01-07,,O2,\n", "V5")
    assert not any(m["classification"] == "REFUND_LINKED" for m in ms2), ms2
    # reversal with incompatible reference must not link
    run3, ms3 = _run(client, owner,
                     "O3,20.00,USD,payment,2026-01-05,,,\n",
                     "RV3,-20.00,USD,reversal,2026-01-07,,WRONGREF,\n", "V6")
    assert not any(m["classification"] == "REVERSAL_LINKED" for m in ms3), ms3


def test_fee_as_separate_transaction(client, owner):
    # gross settlement +100 matches payment exactly; fee row separate stays unmatched (explicit)
    run, ms = _run(client, owner,
                   "PF,100.00,USD,payment,2026-01-05,,,\n",
                   "PF,100.00,USD,settlement,2026-01-06,2.50,,\nFEEONLY,2.50,USD,fee,2026-01-06,,,\n", "V7")
    assert any(m["classification"] == "EXACT_1_1" and m["status"] == "CONFIRMED" for m in ms), ms
    excs = client.get(f"/api/v1/runs/{run['id']}/exceptions?size=500", headers=owner["headers"]).json()["items"]
    assert any(e["evidence"].get("external_reference") == "FEEONLY" for e in excs), excs
