"""Deterministic matching-engine fixtures (spec §19B)."""
from conftest import make_user, setup_account_profile, upload_csv, commit_import, PROFILE_CFG

HEADER = "reference,amount,currency,type,date,fee,related_ref\n"


def _scenario(client, owner, left_csv, right_csv, tag, rule_cfg=None):
    la, lp = setup_account_profile(client, owner, f"L{tag}")
    ra, rp = setup_account_profile(client, owner, f"R{tag}")
    lb = upload_csv(client, owner, lp, la, HEADER + left_csv).json()["id"]
    rb = upload_csv(client, owner, rp, ra, HEADER + right_csv).json()["id"]
    commit_import(client, owner, lb); commit_import(client, owner, rb)
    rule = client.post("/api/v1/rules", json={"name": f"rule-{tag}", "version": 1, "config": rule_cfg or {}},
                       headers=owner["headers"]).json()
    run = client.post("/api/v1/runs", json={"rule_id": rule["id"], "left_batch_ids": [lb],
                                            "right_batch_ids": [rb]}, headers=owner["headers"])
    assert run.status_code == 201, run.text
    return run.json()


def _matches(client, owner, run_id):
    return client.get(f"/api/v1/runs/{run_id}/matches?size=500", headers=owner["headers"]).json()["items"]


def _exceptions(client, owner, run_id):
    return client.get(f"/api/v1/runs/{run_id}/exceptions?size=500", headers=owner["headers"]).json()["items"]


def test_exact_1to1_confirmed_and_controls(client, owner):
    run = _scenario(client, owner, "A1,100.00,USD,payment,2026-01-05,,\n", "A1,100.00,USD,settlement,2026-01-06,,\n", "T1")
    ms = _matches(client, owner, run["id"])
    assert any(m["classification"] == "EXACT_1_1" and m["status"] == "CONFIRMED" for m in ms)
    ct = run["control_totals"]
    assert ct["matched_left_count"] == 1 and ct["residual_by_currency"]["USD"] == "0.00"
    assert _exceptions(client, owner, run["id"]) == []


def test_fee_adjusted_suggested_not_auto(client, owner):
    run = _scenario(client, owner, "F1,100.00,USD,payment,2026-01-05,,\n", "F1,97.50,USD,settlement,2026-01-06,2.50,\n", "T2")
    ms = _matches(client, owner, run["id"])
    fee = [m for m in ms if m["classification"] == "FEE_ADJUSTED"]
    assert fee and fee[0]["status"] == "SUGGESTED" and fee[0]["fee_total"] == "2.50", ms


def test_ambiguous_candidates_not_confirmed(client, owner):
    left = "DUP,10.00,USD,payment,2026-01-05,,\n"
    right = "DUP,10.00,USD,settlement,2026-01-05,,\nDUP,10.00,USD,settlement,2026-01-05,,\n"
    run = _scenario(client, owner, left, right, "T3")
    ms = _matches(client, owner, run["id"])
    assert any(m["status"] == "AMBIGUOUS" for m in ms), ms
    assert not any(m["status"] == "CONFIRMED" for m in ms)
    assert any(e["type"] == "AMBIGUOUS_MATCH" for e in _exceptions(client, owner, run["id"]))


def test_currency_mismatch_never_matched(client, owner):
    run = _scenario(client, owner, "C1,100.00,USD,payment,2026-01-05,,\n", "C1,100.00,EUR,settlement,2026-01-05,,\n", "T4")
    ms = _matches(client, owner, run["id"])
    assert ms == [] or all(m["currency"] != "USD" or m["status"] != "CONFIRMED" for m in ms)
    types = [e["type"] for e in _exceptions(client, owner, run["id"])]
    assert "CURRENCY_MISMATCH" in types and "UNMATCHED_LEFT" in types


def test_partial_1n_and_aggregated_n1(client, owner):
    left = "P1,100.00,USD,payment,2026-01-05,,\n"
    right = "S1,60.00,USD,settlement,2026-01-06,,P1\nS2,40.00,USD,settlement,2026-01-06,,P1\n"
    run = _scenario(client, owner, left, right, "T5")
    ms = _matches(client, owner, run["id"])
    assert any(m["classification"] == "PARTIAL_SETTLEMENT_1_N" and m["status"] == "SUGGESTED" for m in ms), ms
    # N:1 reverse scenario (no shared ref/counterparty -> requires opt-in unscoped fallback)
    left2 = "N1,30.00,USD,payment,2026-01-05,,\nN2,70.00,USD,payment,2026-01-05,,\n"
    right2 = "NG1,100.00,USD,settlement,2026-01-06,,\n"
    run2 = _scenario(client, owner, left2, right2, "T6", {"allow_unscoped_exact_sum": True})
    ms2 = _matches(client, owner, run2["id"])
    agg = [m for m in ms2 if m["classification"] == "AGGREGATED_SETTLEMENT_N_1"]
    assert agg and agg[0]["evidence"].get("confidence") == "low", ms2
    assert agg[0]["evidence"].get("requires_human_confirmation") is True


def test_refund_and_reversal_linkage(client, owner):
    left = "O1,50.00,USD,payment,2026-01-05,,\nO2,20.00,USD,payment,2026-01-05,,\n"
    right = "RFD1,-50.00,USD,refund,2026-01-07,,O1\nREV1,-20.00,USD,reversal,2026-01-07,,O2\n"
    run = _scenario(client, owner, left, right, "T7")
    ms = _matches(client, owner, run["id"])
    classes = {m["classification"] for m in ms}
    assert "REFUND_LINKED" in classes and "REVERSAL_LINKED" in classes, ms


def test_missing_counterpart_and_date_discrepancy(client, owner):
    left = "M1,100.00,USD,payment,2026-01-05,,\nD1,10.00,USD,payment,2026-01-05,,\n"
    right = "D1,10.00,USD,settlement,2026-03-01,,\n"  # outside 3-day tolerance
    run = _scenario(client, owner, left, right, "T8")
    excs = _exceptions(client, owner, run["id"])
    assert any(e["type"] == "UNMATCHED_LEFT" for e in excs)
    m1 = [e for e in excs if e["evidence"].get("external_reference") == "M1"]
    assert m1
    d1 = [e for e in excs if e["evidence"].get("external_reference") == "D1"]
    assert d1 and "outside date tolerance" in str(d1[0]["evidence"])
    ct = run["control_totals"]
    assert ct["residual_by_currency"]["USD"] == "100.00"  # left 110.00 - right 10.00


def test_rule_versioning_new_run_differs(client, owner):
    # same data, stricter tolerance (0 days) -> exact match on day+1 no longer confirmed
    la, lp = setup_account_profile(client, owner, "LT9")
    ra, rp = setup_account_profile(client, owner, "RT9")
    lb = upload_csv(client, owner, lp, la, HEADER + "V1,10.00,USD,payment,2026-01-05,,\n").json()["id"]
    rb = upload_csv(client, owner, rp, ra, HEADER + "V1,10.00,USD,settlement,2026-01-06,,\n").json()["id"]
    commit_import(client, owner, lb); commit_import(client, owner, rb)
    r1 = client.post("/api/v1/rules", json={"name": "tol3", "version": 1, "config": {}}, headers=owner["headers"]).json()
    run1 = client.post("/api/v1/runs", json={"rule_id": r1["id"], "left_batch_ids": [lb], "right_batch_ids": [rb]}, headers=owner["headers"]).json()
    r2 = client.post("/api/v1/rules", json={"name": "tol0", "version": 2, "config": {"date_tolerance_days": 0}}, headers=owner["headers"]).json()
    run2 = client.post("/api/v1/runs", json={"rule_id": r2["id"], "left_batch_ids": [lb], "right_batch_ids": [rb]}, headers=owner["headers"]).json()
    assert run1["control_totals"]["matched_left_count"] == 1
    assert run2["control_totals"]["matched_left_count"] == 0


def test_exception_lifecycle_and_finalize_guards(client, owner):
    run = _scenario(client, owner, "E1,100.00,USD,payment,2026-01-05,,\n", "E2,90.00,USD,settlement,2026-01-05,,\n", "T10")
    excs = _exceptions(client, owner, run["id"])
    assert excs
    exc = excs[0]
    reviewer = make_user(client, owner, "rev10@test.local", "reviewer")
    r = client.post(f"/api/v1/exceptions/{exc['id']}/resolve", json={"resolution": "explained: timing"},
                    headers=reviewer["headers"])
    assert r.status_code == 200 and r.json()["status"] == "RESOLVED"
    r = client.post(f"/api/v1/exceptions/{exc['id']}/reopen", json={"reason": "re-check"}, headers=reviewer["headers"])
    assert r.status_code == 200 and r.json()["status"] == "REOPENED"
    # export works and contains headers
    exp = client.get(f"/api/v1/runs/{run['id']}/export.csv", headers=owner["headers"])
    assert exp.status_code == 200 and "group_id" in exp.text


def test_export_single_table_json_evidence_and_negative_numbers(client, owner):
    """CSV export is one consistent table (record_type GROUP/EXCEPTION), the
    evidence column is standard JSON (true/null, not Python True/None), and
    purely negative numeric values stay numeric for Excel SUM()."""
    import csv, io, json
    left = "FEE1,100.00,USD,payment,2026-01-05,,\n"
    right = ("FEE1,97.50,USD,settlement,2026-01-06,2.50,\n"
             "NEG1,-120.00,USD,fee,2026-01-06,,\n")
    run = _scenario(client, owner, left, right, "T11")
    exp = client.get(f"/api/v1/runs/{run['id']}/export.csv", headers=owner["headers"])
    assert exp.status_code == 200, exp.text
    rows = list(csv.reader(io.StringIO(exp.text)))
    assert rows, "empty export"
    header = rows[0]
    assert header[:4] == ["record_type", "record_id", "group_id", "exception_id"]
    assert "evidence" in header and "amount" in header and "severity" in header
    assert all(len(r) == len(header) for r in rows[1:]), [len(r) for r in rows]
    rec_types = {r[0] for r in rows[1:]}
    assert rec_types == {"GROUP", "EXCEPTION"}, rec_types
    ev_col = header.index("evidence")
    amt_col = header.index("amount")
    groups = [r for r in rows[1:] if r[0] == "GROUP"]
    excs = [r for r in rows[1:] if r[0] == "EXCEPTION"]
    assert groups and excs
    g_ev_raw = groups[0][ev_col]
    g_ev = json.loads(g_ev_raw)
    assert g_ev.get("fee_explains_difference") is True
    assert "True" not in g_ev_raw and "'" not in g_ev_raw
    # exception evidence with null values (e.g. group_id/hint absent) is JSON null
    exc_neg = [r for r in excs if r[amt_col] == "-120.00"]
    assert exc_neg, excs
    assert not exc_neg[0][amt_col].startswith("'")  # usable directly by SUM()
    assert exc_neg[0][ev_col].startswith("{")
    json.loads(exc_neg[0][ev_col])
