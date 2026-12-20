"""Root-cause regressions from a real French-export reconciliation run.

Fixture pair (exact bytes, v1 structure, never modified):
  fixtures/v1_factures.csv  — reference;date_facture;client;libelle;montant
  fixtures/v1_releve.csv    — date_operation;reference;libelle;montant

Profiles map `description` (libelle) and `counterparty` (client) alongside the
existing mandatory columns; rule facture-demo v1 uses date_tolerance_days=5 and
fee_tolerance_amount=30.00.
"""
import uuid
from pathlib import Path

from conftest import commit_import, make_user

FIXTURES = Path(__file__).resolve().parent / "fixtures"

FACT_CFG = {
    "column_mapping": {
        "external_reference": "reference", "amount": "montant",
        "transaction_date": "date_facture", "description": "libelle",
        "counterparty": "client",
    },
    "date_format": "%d/%m/%Y", "decimal_separator": ",", "thousands_separator": " ",
    "sign_convention": "SIGNED_AS_PROVIDED", "default_currency": "DZD",
    "csv_delimiter": ";", "encoding": "utf-8",
    "required_columns": ["external_reference", "amount", "transaction_date"],
}
BANK_CFG = {
    "column_mapping": {
        "external_reference": "reference", "amount": "montant",
        "transaction_date": "date_operation", "description": "libelle",
    },
    "date_format": "%d/%m/%Y", "decimal_separator": ",", "thousands_separator": " ",
    "sign_convention": "SIGNED_AS_PROVIDED", "default_currency": "DZD",
    "csv_delimiter": ";", "encoding": "utf-8",
    "required_columns": ["external_reference", "amount", "transaction_date"],
}
RULE_CFG = {
    "date_tolerance_days": 5, "reference_normalization": "trim",
    "fee_tolerance_amount": "30.00", "auto_confirm_exact": True,
    "max_group_size": 4, "candidate_search_limit": 20000,
    "group_candidate_cap": 50, "suggest_unique_amount": True,
}


def _register(client):
    sfx = uuid.uuid4().hex[:8]
    r = client.post("/api/v1/auth/register", json={
        "org_name": f"V1 Regressions {sfx}", "email": f"v1-{sfx}@test.local",
        "password": "v1-pass-12345"})
    assert r.status_code == 201, r.text
    return {"headers": {"Authorization": f"Bearer {r.json()['access_token']}"}}


def _import_fixture(client, auth, kind, cfg):
    H = auth["headers"]
    acct = client.post("/api/v1/accounts", json={"name": f"{kind} account {uuid.uuid4().hex[:6]}"},
                       headers=H)
    assert acct.status_code == 201, acct.text
    prof = client.post("/api/v1/import-profiles", json={
        "account_id": acct.json()["id"], "name": f"{kind} profile {uuid.uuid4().hex[:6]}",
        "version": 1, "config": cfg}, headers=H)
    assert prof.status_code == 201, prof.text
    if kind == "factures":
        fname, orig, expected_rows = "v1_factures.csv", "demo_factures_clients.csv", 11
    else:
        fname, orig, expected_rows = "v1_releve.csv", "demo_releve_bancaire.csv", 10
    data = (FIXTURES / fname).read_bytes()  # exact v1 bytes, untouched
    up = client.post("/api/v1/imports", headers=H,
                     data={"profile_id": prof.json()["id"], "account_id": acct.json()["id"]},
                     files={"file": (orig, data, "text/csv")})
    assert up.status_code == 201, up.text
    assert up.json()["total_rows"] == expected_rows, up.json()
    assert up.json()["valid_rows"] == expected_rows and up.json()["invalid_rows"] == 0, up.json()
    commit_import(client, auth, up.json()["id"])
    return up.json()["id"]


def _run_v1(client, rule_overrides=None):
    auth = _register(client)
    H = auth["headers"]
    left_batch = _import_fixture(client, auth, "factures", FACT_CFG)
    right_batch = _import_fixture(client, auth, "releve", BANK_CFG)
    cfg = dict(RULE_CFG)
    cfg.update(rule_overrides or {})
    rule = client.post("/api/v1/rules", json={"name": "facture-demo", "version": 1, "config": cfg},
                       headers=H)
    assert rule.status_code == 201, rule.text
    run = client.post("/api/v1/runs", json={
        "rule_id": rule.json()["id"], "left_batch_ids": [left_batch],
        "right_batch_ids": [right_batch]}, headers=H)
    assert run.status_code == 201, run.text
    run = run.json()
    matches = client.get(f"/api/v1/runs/{run['id']}/matches?size=500", headers=H).json()["items"]
    exceptions = client.get(f"/api/v1/runs/{run['id']}/exceptions?size=500", headers=H).json()["items"]
    return {"auth": auth, "H": H, "run": run, "matches": matches, "exceptions": exceptions,
            "totals": run["control_totals"]}


def _refs(group, side):
    return sorted(m["external_reference"] for m in group["members"] if m["side"] == side)


def _group(matches, classification=None, status=None, left_refs=None, right_refs=None):
    for m in matches:
        if classification and m["classification"] != classification:
            continue
        if status and m["status"] != status:
            continue
        if left_refs is not None and _refs(m, "left") != sorted(left_refs):
            continue
        if right_refs is not None and _refs(m, "right") != sorted(right_refs):
            continue
        return m
    return None


def test_fix1_memo_token_exact_auto_confirms_fac_101(client):
    r = _run_v1(client)
    g = _group(r["matches"], "EXACT_1_1", "CONFIRMED", ["FAC-2026-101"], ["VIR-9001"])
    assert g, [(m["classification"], m["status"], _refs(m, "left"), _refs(m, "right"))
               for m in r["matches"]]
    assert "FAC-2026-101" in g["evidence"]["reference_tokens"]
    assert r["totals"]["confirmed_left_count"] == 1 and r["totals"]["confirmed_right_count"] == 1
    # no UNMATCHED exception for FAC-2026-101 / VIR-9001
    unmatched = [e for e in r["exceptions"] if e["type"].startswith("UNMATCHED")]
    refs = {e["evidence"].get("external_reference") for e in unmatched}
    assert "FAC-2026-101" not in refs and "VIR-9001" not in refs
    # the memo/counterparty values were persisted from the new optional mappings
    right_member = [m for m in g["members"] if m["side"] == "right"][0]
    detail = client.get(f"/api/v1/transactions/{right_member['transaction_id']}", headers=r["H"]).json()
    assert detail["memo"] == "VIREMENT RECU FAC-2026-101 HORIZON TECH"
    assert "MONTA" not in str(detail["memo"]).upper()
    left_member = [m for m in g["members"] if m["side"] == "left"][0]
    ldetail = client.get(f"/api/v1/transactions/{left_member['transaction_id']}", headers=r["H"]).json()
    assert ldetail["counterparty"] == "SARL Horizon Tech"
    assert ldetail["memo"] == "Prestation conseil cloud"


def test_fix2_fee_tolerance_30_matches_fac_102_and_confirms(client):
    r = _run_v1(client)
    g = _group(r["matches"], "FEE_ADJUSTED", "SUGGESTED", ["FAC-2026-102"], ["VIR-9002"])
    assert g, [(m["classification"], m["status"], _refs(m, "left"), _refs(m, "right"))
               for m in r["matches"]]
    assert g["fee_total"] == "30.00"
    assert g["left_total"] == "4250.50" and g["right_total"] == "4220.50"
    assert g["evidence"]["equation"] == "4250.50 == 4220.50 + 30.00 (same-direction signed)"
    assert g["evidence"]["fee_tolerance_consumed"] == "30.00"
    assert g["evidence"]["fee_tolerance_amount"] == "30.00"
    # confirmation must accept the explicitly recorded group fee difference
    reviewer = make_user(client, r["auth"], f"v1-rev-{uuid.uuid4().hex[:8]}@test.local", "reviewer")
    ok = client.post(f"/api/v1/matches/{g['id']}/confirm", json={"reason": "bank fee verified"},
                     headers=reviewer["headers"])
    assert ok.status_code == 200, ok.text
    assert ok.json()["status"] == "CONFIRMED"
    # with fee tolerance 0 the same pair is NOT matched (documented AMOUNT_DISCREPANCY)
    r0 = _run_v1(client, {"fee_tolerance_amount": "0.00"})
    assert _group(r0["matches"], "FEE_ADJUSTED", None, ["FAC-2026-102"], ["VIR-9002"]) is None
    assert r0["totals"]["unmatched_left_count"] == 4  # FAC-102 joins 109/110/111
    assert r0["totals"]["pending_left_count"] == 5
    from decimal import Decimal as _Dec
    exc = [e for e in r0["exceptions"] if e["type"] == "AMOUNT_DISCREPANCY"
           and e["evidence"].get("left_amount") is not None
           and _Dec(str(e["evidence"]["left_amount"])) == _Dec("4250.50")]
    assert exc, [e for e in r0["exceptions"] if e["type"] == "AMOUNT_DISCREPANCY"]


def test_fix2_split_1n_104_across_four_days_scoped_by_memo_token(client):
    r = _run_v1(client)
    g = _group(r["matches"], "PARTIAL_SETTLEMENT_1_N", "SUGGESTED",
               ["FAC-2026-104"], ["VIR-9004", "VIR-9005"])
    assert g, [(m["classification"], _refs(m, "left"), _refs(m, "right")) for m in r["matches"]]
    assert g["left_total"] == "4000.00" and g["right_total"] == "4000.00"
    assert g["evidence"]["matched_on"] == ["shared_reference_token", "exact_sum"]
    assert "FAC-2026-104" in g["evidence"]["scope"]
    # VIR-9005 is 4 days after the invoice (within the rule's 5-day window)
    assert r["totals"]["unmatched_left_count"] == 3
    assert r["totals"]["unmatched_right_count"] == 1


def test_fix2_counterparty_aggregation_and_no_false_5000_match(client):
    r = _run_v1(client)
    g = _group(r["matches"], "AGGREGATED_SETTLEMENT_N_1", "SUGGESTED",
               ["FAC-2026-105", "FAC-2026-106"], ["VIR-9006"])
    assert g, [(m["classification"], _refs(m, "left"), _refs(m, "right")) for m in r["matches"]]
    assert g["left_total"] == "3000.00" and g["right_total"] == "3000.00"
    assert g["evidence"]["matched_on"] == ["matching_counterparty", "exact_sum"]
    assert [s.upper() for s in g["evidence"]["scope"]] == ["SARL ATLAS SERVICES"]
    # The historical false positive 1,800 + 3,200 = 5,000 vs VIR-9001 must be gone:
    # VIR-9001 appears ONLY in the exact FAC-2026-101 group.
    with_9001 = [m for m in r["matches"] if "VIR-9001" in _refs(m, "right")]
    assert len(with_9001) == 1
    assert with_9001[0]["classification"] == "EXACT_1_1"
    assert _refs(with_9001[0], "left") == ["FAC-2026-101"]
    assert _group(r["matches"], "AGGREGATED_SETTLEMENT_N_1", None,
                  ["FAC-2026-105", "FAC-2026-107"], ["VIR-9001"]) is None
    # Even with the unscoped fallback explicitly enabled, higher-priority passes
    # consume those rows first and the false positive does not reappear.
    r2 = _run_v1(client, {"allow_unscoped_exact_sum": True})
    with_9001b = [m for m in r2["matches"] if "VIR-9001" in _refs(m, "right")]
    assert len(with_9001b) == 1 and with_9001b[0]["classification"] == "EXACT_1_1"
    assert _group(r2["matches"], None, None, None, ["VIR-9001"])["status"] == "CONFIRMED"


def test_fix3_unique_amount_suggests_fac_103_via_vir_9003(client):
    r = _run_v1(client)
    g = _group(r["matches"], "SUGGESTED_UNIQUE_AMOUNT", "SUGGESTED",
               ["FAC-2026-103"], ["VIR-9003"])
    assert g, [(m["classification"], _refs(m, "left"), _refs(m, "right")) for m in r["matches"]]
    assert g["left_total"] == "3120.75" and g["right_total"] == "3120.75"
    assert g["evidence"]["matched_on"] == ["amount", "currency", "date_window"]


def test_fix4_ambiguous_108_vs_two_2400_credits_is_surfaced_and_422_guarded(client):
    r = _run_v1(client)
    ambiguous = [m for m in r["matches"] if m["classification"] == "AMBIGUOUS"]
    assert len(ambiguous) == 1, [(m["classification"], _refs(m, "left"), _refs(m, "right"))
                                 for m in r["matches"]]
    g = ambiguous[0]
    assert g["status"] == "AMBIGUOUS"
    assert _refs(g, "left") == ["FAC-2026-108"]
    assert _refs(g, "right") == ["VIR-9008", "VIR-9009"]
    assert r["totals"]["ambiguous_left_count"] == 1
    assert r["totals"]["ambiguous_right_count"] == 2
    exc = [e for e in r["exceptions"] if e["type"] == "AMBIGUOUS_MATCH"]
    assert len(exc) == 1
    ev = exc[0]["evidence"]
    assert ev["group_id"] == g["id"]
    right_ids = {m["transaction_id"] for m in g["members"] if m["side"] == "right"}
    left_ids = {m["transaction_id"] for m in g["members"] if m["side"] == "left"}
    assert set(ev["candidate_right_ids"]) == right_ids
    assert set(ev["transaction_ids"]) == (right_ids | left_ids)
    reviewer = make_user(client, r["auth"], f"v1-amb-{uuid.uuid4().hex[:8]}@test.local", "reviewer")
    RH = reviewer["headers"]
    # confirm without selection/disambiguation -> 422
    assert client.post(f"/api/v1/matches/{g['id']}/confirm", json={"reason": "all"},
                       headers=RH).status_code == 422
    # explicit selection of ONE alternative confirms exactly that pair
    one_right = sorted(right_ids)[0]
    left_id = sorted(left_ids)[0]
    ok = client.post(f"/api/v1/matches/{g['id']}/confirm",
                     json={"selected_left_ids": [left_id], "selected_right_ids": [one_right],
                           "reason": "selected VIR-9008 against bank statement"}, headers=RH)
    assert ok.status_code == 200, ok.text
    ct = client.get(f"/api/v1/runs/{r['run']['id']}", headers=r["H"]).json()["control_totals"]
    assert ct["ambiguous_right_count"] == 1  # the other 2,400 alternative stays ambiguous
    assert ct["ambiguous_left_count"] == 0
    assert ct["confirmed_left_count"] == 2 and ct["confirmed_right_count"] == 2


def test_fix_full_v1_scenario_totals_refund_and_conservation(client):
    r = _run_v1(client)
    ct = r["totals"]
    assert ct["left_totals_by_currency"] == {"DZD": "33270.25"}
    assert ct["right_totals_by_currency"] == {"DZD": "20821.25"}
    assert ct["residual_by_currency"] == {"DZD": "12449.00"}
    assert (ct["left_count"], ct["right_count"]) == (11, 10)
    assert (ct["confirmed_left_count"], ct["confirmed_right_count"]) == (1, 1)
    assert (ct["pending_left_count"], ct["pending_right_count"]) == (6, 6)
    assert (ct["ambiguous_left_count"], ct["ambiguous_right_count"]) == (1, 2)
    assert (ct["unmatched_left_count"], ct["unmatched_right_count"]) == (3, 1)
    for side in ("left", "right"):
        assert (ct[f"confirmed_{side}_count"] + ct[f"pending_{side}_count"] +
                ct[f"ambiguous_{side}_count"] + ct[f"unmatched_{side}_count"] == ct[f"{side}_count"])
    unmatched_left = sorted(e["evidence"]["external_reference"] for e in r["exceptions"]
                            if e["type"] == "UNMATCHED_LEFT")
    unmatched_right = sorted(e["evidence"]["external_reference"] for e in r["exceptions"]
                             if e["type"] == "UNMATCHED_RIGHT")
    assert unmatched_left == ["FAC-2026-109", "FAC-2026-110", "FAC-2026-111"]
    assert unmatched_right == ["FRA-9010"]
    # FAC-2026-107 (avoir) pairs with its opposite-direction settlement VIR-9007
    refund = _group(r["matches"], "REFUND_LINKED", "SUGGESTED", ["FAC-2026-107"], ["VIR-9007"])
    assert refund, [(m["classification"], _refs(m, "left"), _refs(m, "right")) for m in r["matches"]]
    assert refund["left_total"] == "3200.00" and refund["right_total"] == "-3200.00"
    assert "FAC-2026-107" in refund["evidence"]["linked_via"]
    reviewer = make_user(client, r["auth"], f"v1-ref-{uuid.uuid4().hex[:8]}@test.local", "reviewer")
    ok = client.post(f"/api/v1/matches/{refund['id']}/confirm", json={"reason": "avoir verified"},
                     headers=reviewer["headers"])
    assert ok.status_code == 200, ok.text


def test_fix5_sign_type_safety_refund_positive_flagged_at_staging(client):
    auth = _register(client)
    H = auth["headers"]
    sfx = uuid.uuid4().hex[:6]
    acct = client.post("/api/v1/accounts", json={"name": f"Staging {sfx}"}, headers=H).json()
    cfg = {
        "column_mapping": {"external_reference": "reference", "amount": "amount",
                           "currency": "currency", "transaction_type": "type",
                           "transaction_date": "date"},
        "date_format": "%Y-%m-%d", "decimal_separator": ".", "thousands_separator": ",",
        "sign_convention": "SIGNED_AS_PROVIDED",
        "required_columns": ["external_reference", "amount", "currency", "transaction_date"],
    }
    prof = client.post("/api/v1/import-profiles", json={
        "account_id": acct["id"], "name": f"Staging profile {sfx}", "version": 1, "config": cfg}, headers=H)
    assert prof.status_code == 201, prof.text
    csv_text = ("reference,amount,currency,type,date\n"
                f"AV-POS-{sfx},1000.00,DZD,Avoir,2026-01-05\n"
                f"CN-POS-{sfx},500.00,DZD,credit_note,2026-01-06\n"
                f"AV-NEG-{sfx},-1000.00,DZD,Avoir,2026-01-05\n"
                f"FAC-{sfx},1000.00,DZD,Facture,2026-01-05\n")
    up = client.post("/api/v1/imports", headers=H,
                     data={"profile_id": prof.json()["id"], "account_id": acct["id"]},
                     files={"file": (f"staging_{sfx}.csv", csv_text.encode(), "text/csv")})
    assert up.status_code == 201, up.text
    body = up.json()
    assert body["total_rows"] == 4 and body["valid_rows"] == 2 and body["invalid_rows"] == 2
    rows = client.get(f"/api/v1/imports/{body['id']}/rows", headers=H).json()["items"]
    by_ref = {r["raw"]["reference"]: r for r in rows}
    for ref in (f"AV-POS-{sfx}", f"CN-POS-{sfx}"):
        assert not by_ref[ref]["is_valid"]
        msg = "; ".join(by_ref[ref]["validation_errors"]).lower()
        assert "sign/type safety" in msg and "refund" in msg and "positive" in msg, msg
        assert by_ref[ref]["raw"]["amount"] == ("1000.00" if ref.startswith("AV") else "500.00")
    assert by_ref[f"AV-NEG-{sfx}"]["is_valid"]
    assert by_ref[f"FAC-{sfx}"]["is_valid"]
    committed = commit_import(client, auth, body["id"])
    assert committed["created_transactions"] == 2
    # no silent coercion: the positive avoir never became a transaction
    txns = client.get(f"/api/v1/transactions?page=1&size=100&q_text={sfx}", headers=H).json()["items"]
    refs = {t["external_reference"] for t in txns}
    assert refs == {f"AV-NEG-{sfx}", f"FAC-{sfx}"}


def test_profile_memo_alias_and_rule_fee_tolerance_validation(client):
    auth = _register(client)
    H = auth["headers"]
    sfx = uuid.uuid4().hex[:6]
    acct = client.post("/api/v1/accounts", json={"name": f"MemoAlias {sfx}"}, headers=H).json()
    cfg = {
        "column_mapping": {"external_reference": "reference", "amount": "amount",
                           "currency": "currency", "transaction_date": "date",
                           "memo": "libelle", "counterparty": "client"},
        "date_format": "%Y-%m-%d", "decimal_separator": ".", "thousands_separator": ",",
        "sign_convention": "SIGNED_AS_PROVIDED",
        "required_columns": ["external_reference", "amount", "currency", "transaction_date"],
    }
    prof = client.post("/api/v1/import-profiles", json={
        "account_id": acct["id"], "name": f"Memo profile {sfx}", "version": 1, "config": cfg}, headers=H)
    assert prof.status_code == 201, prof.text
    csv_text = ("reference,amount,currency,date,libelle,client\n"
                f"MB-{sfx},10.00,DZD,2026-01-05,VIREMENT FAC-2026-101,SARL TEST\n")
    up = client.post("/api/v1/imports", headers=H,
                     data={"profile_id": prof.json()["id"], "account_id": acct["id"]},
                     files={"file": (f"memo_{sfx}.csv", csv_text.encode(), "text/csv")})
    assert up.status_code == 201, up.text
    assert up.json()["valid_rows"] == 1
    commit_import(client, auth, up.json()["id"])
    txn = client.get(f"/api/v1/transactions?page=1&size=100&q_text=MB-{sfx}", headers=H).json()["items"][0]
    assert txn["memo"] == "VIREMENT FAC-2026-101"
    assert txn["counterparty"] == "SARL TEST"

    # rule fee_tolerance_amount is Decimal-validated and surfaced in saved config
    bad_neg = client.post("/api/v1/rules", json={"name": "bad-neg", "version": 1,
                                                  "config": {"fee_tolerance_amount": "-1"}}, headers=H)
    assert bad_neg.status_code == 422, bad_neg.text
    bad_txt = client.post("/api/v1/rules", json={"name": "bad-txt", "version": 1,
                                                  "config": {"fee_tolerance_amount": "abc"}}, headers=H)
    assert bad_txt.status_code == 422, bad_txt.text
    good = client.post("/api/v1/rules", json={"name": "fee-check", "version": 1,
                                               "config": {"date_tolerance_days": 5,
                                                          "fee_tolerance_amount": "30.00"}}, headers=H)
    assert good.status_code == 201, good.text
    assert good.json()["config"]["fee_tolerance_amount"] == "30.00"
    assert good.json()["config"]["allow_unscoped_exact_sum"] is False
    listed = [r for r in client.get("/api/v1/rules", headers=H).json() if r["name"] == "fee-check"][0]
    assert listed["config"]["fee_tolerance_amount"] == "30.00"
    default_rule = client.post("/api/v1/rules", json={"name": "default-fee", "version": 1,
                                                       "config": {}}, headers=H)
    assert default_rule.status_code == 201
    assert default_rule.json()["config"]["fee_tolerance_amount"] == "0.00"
    per_cur = client.post("/api/v1/rules", json={"name": "per-cur", "version": 1,
                                                  "config": {"fee_tolerance_by_currency": {"DZD": "30.00"}}},
                          headers=H)
    assert per_cur.status_code == 201, per_cur.text
    bad_cur = client.post("/api/v1/rules", json={"name": "bad-cur", "version": 1,
                                                  "config": {"fee_tolerance_by_currency": {"ZZZ": "1.00"}}},
                          headers=H)
    assert bad_cur.status_code == 422, bad_cur.text
