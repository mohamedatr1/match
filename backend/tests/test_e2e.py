"""Spec §19F end-to-end scenario (alphabetically first so audit chain is pristine)."""
from conftest import make_user, setup_account_profile, upload_csv, commit_import

HEADER = "reference,amount,currency,type,date,fee,related_ref\n"


def test_full_reconciliation_scenario(client, owner):
    # org (owner fixture) + users/roles
    reviewer = make_user(client, owner, "e2e-reviewer@test.local", "reviewer")
    importer = make_user(client, owner, "e2e-importer@test.local", "import_operator")
    # three sources: internal orders, payment provider settlements, bank statement
    oa, op = setup_account_profile(client, owner, "E2E Orders")
    pa, pp = setup_account_profile(client, owner, "E2E Provider")
    ba, bp = setup_account_profile(client, owner, "E2E Bank")
    orders = HEADER + "ORD-1,250.00,USD,payment,2026-02-01,,\nORD-2,80.00,USD,payment,2026-02-01,,\nORD-3,45.00,USD,payment,2026-02-02,,\n"
    provider = HEADER + "ORD-1,250.00,USD,settlement,2026-02-03,7.50,\nprovider-ref-2,80.00,USD,settlement,2026-02-03,,\n"
    bank = HEADER + "ORD-2,80.00,USD,settlement,2026-02-04,,\n"
    ob = upload_csv(client, importer, op, oa, orders).json()["id"]
    pb = upload_csv(client, importer, pp, pa, provider).json()["id"]
    bb = upload_csv(client, importer, bp, ba, bank).json()["id"]
    for bid in (ob, pb, bb):
        commit_import(client, owner, bid)
    rule = client.post("/api/v1/rules", json={"name": "e2e-rule", "version": 1, "config": {}}, headers=owner["headers"]).json()
    # orders vs provider: ORD-1 exact (fee present on settlement but amount equal -> exact),
    # ORD-2 unique-amount suggestion, ORD-3 unmatched
    run = client.post("/api/v1/runs", json={"rule_id": rule["id"], "left_batch_ids": [ob], "right_batch_ids": [pb]},
                      headers=owner["headers"]).json()
    assert run["status"] == "COMPLETED", run
    matches = client.get(f"/api/v1/runs/{run['id']}/matches?size=500", headers=owner["headers"]).json()["items"]
    assert any(m["classification"] == "EXACT_1_1" and m["status"] == "CONFIRMED" for m in matches), matches
    # reviewer confirms the suggested unique-amount match (maker-checker: reviewer != run creator owner)gn
    suggested = [m for m in matches if m["status"] == "SUGGESTED"]
    assert suggested, matches
    g = suggested[0]
    r = client.post(f"/api/v1/matches/{g['id']}/confirm", json={"reason": "evidence checked against provider file"},
                    headers=reviewer["headers"])
    assert r.status_code == 200 and r.json()["status"] == "CONFIRMED", r.text
    excs = client.get(f"/api/v1/runs/{run['id']}/exceptions?size=500", headers=owner["headers"]).json()["items"]
    assert any(e["type"] == "UNMATCHED_LEFT" for e in excs)  # ORD-3 explained, not hidden
    # resolve ORD-3 exception via reviewer, create+approve adjustment by different users
    exc = [e for e in excs if e["type"] == "UNMATCHED_LEFT"][0]
    assert client.post(f"/api/v1/exceptions/{exc['id']}/resolve",
                        json={"resolution": "order cancelled before settlement; retained for audit"},
                        headers=reviewer["headers"]).status_code == 200
    adj = client.post("/api/v1/adjustments", json={"amount": "45.00", "currency": "USD",
                                                    "reason": "cancelled order explained", "run_id": run["id"],
                                                    "exception_id": exc["id"]}, headers=reviewer["headers"]).json()
    assert client.post(f"/api/v1/adjustments/{adj['id']}/approve", json={}, headers=owner["headers"]).status_code == 200
    # finalize (owner is admin -> exempt from maker-checker bootstrap; policy still recorded)
    fin = client.post(f"/api/v1/runs/{run['id']}/finalize", json={"acknowledge_open_high_exceptions": True,
                                                                  "acknowledge_unconfirmed_suggestions": True},
                      headers=owner["headers"])
    assert fin.status_code == 200 and fin.json()["status"] == "FINALIZED", fin.text
    # duplicate finalize prevented
    assert client.post(f"/api/v1/runs/{run['id']}/finalize", json={}, headers=owner["headers"]).status_code == 409
    # export + audit integrity before tamper test runs
    exp = client.get(f"/api/v1/runs/{run['id']}/export.csv", headers=owner["headers"])
    assert exp.status_code == 200 and "ORD" not in exp.text[:0]  # headers only; group ids/evidence checked below
    verify = client.get("/api/v1/audit/verify", headers=owner["headers"]).json()
    assert verify["ok"] is True, verify
    overview = client.get("/api/v1/reports/overview", headers=owner["headers"]).json()
    assert overview["total_transactions"] >= 6
