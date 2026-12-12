"""Live E2E against a RUNNING Match server (no Docker needed).
Usage: start the server first (scripts\\start.ps1), then:
  .venv\\Scripts\\python scripts\\e2e_live.py [base_url]
Verifies: health, SPA serving, register/login, users/roles, profiles,
CSV import+commit (maker-checker path via owner), reconciliation run,
match confirmation by reviewer, exception resolution, adjustment approval,
finalization (+duplicate guard), CSV export, audit verification. Exits
non-zero on the first failure. Uses a fresh org each run (rerunnable)."""
import io, sys, uuid
import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8011"
FAILURES = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  {extra}" if extra and not cond else ""))
    if not cond:
        FAILURES.append(name)
    return cond


def main():
    c = httpx.Client(base_url=BASE, timeout=30)
    suffix = uuid.uuid4().hex[:8]
    # system + SPA
    r = c.get("/health"); check("GET /health", r.status_code == 200 and r.json().get("status") == "ok", r.text[:200])
    r = c.get("/")
    check("GET / serves SPA (not 404)", r.status_code == 200 and 'id="root"' in r.text, f"{r.status_code} {r.text[:120]}")
    r = c.get("/api/v1/does-not-exist")
    check("unknown /api/* returns JSON 404 (not SPA shell)", r.status_code == 404 and r.headers.get("content-type", "").find("json") >= 0, f"{r.status_code}")
    # auth
    email = f"live-{suffix}@test.local"
    r = c.post("/api/v1/auth/register", json={"org_name": f"Live E2E {suffix}", "email": email, "password": "live-pass-123"})
    if not check("register org+owner", r.status_code == 201, r.text[:200]): return done()
    H = {"Authorization": f"Bearer {r.json()['access_token']}"}
    r = c.post("/api/v1/auth/login", json={"email": email, "password": "live-pass-123"})
    check("login", r.status_code == 200, r.text[:200])
    check("bad login rejected", c.post("/api/v1/auth/login", json={"email": email, "password": "wrong"}).status_code == 401)
    # reviewer user
    r = c.post("/api/v1/users", json={"email": f"rev-{suffix}@test.local", "password": "rev-pass-123", "role": "reviewer"}, headers=H)
    check("create reviewer", r.status_code == 201, r.text[:200])
    RH = {"Authorization": f"Bearer {c.post('/api/v1/auth/login', json={'email': f'rev-{suffix}@test.local', 'password': 'rev-pass-123'}).json()['access_token']}"}
    cfg = {"column_mapping": {"external_reference": "reference", "amount": "amount", "currency": "currency",
                              "transaction_type": "type", "transaction_date": "date", "fee_amount": "fee",
                              "related_reference": "related_ref"},
           "date_format": "%Y-%m-%d", "decimal_separator": ".", "thousands_separator": ",",
           "required_columns": ["external_reference", "amount", "currency", "transaction_date"]}
    def acct_profile(name):
        a = c.post("/api/v1/accounts", json={"name": name}, headers=H).json()
        p = c.post("/api/v1/import-profiles", json={"account_id": a["id"], "name": name + " CSV", "version": 1, "config": cfg}, headers=H).json()
        return a["id"], p["id"]
    la, lp = acct_profile("Live Orders"); ra, rp = acct_profile("Live Provider")
    H1 = "reference,amount,currency,type,date,fee,related_ref\n"
    def upload(pid, aid, text, fn):
        return c.post("/api/v1/imports", headers=H, data={"profile_id": pid, "account_id": aid},
                      files={"file": (fn, text.encode(), "text/csv")})
    left = upload(lp, la, H1 + "L1,100.00,USD,payment,2026-01-05,,\nL2,50.00,USD,payment,2026-01-05,,\nL3,25.00,USD,payment,2026-01-06,,\n", "orders.csv")
    right = upload(rp, ra, H1 + "L1,100.00,USD,settlement,2026-01-06,,\nPX,50.00,USD,settlement,2026-01-06,,\n", "provider.csv")
    check("stage imports", left.status_code == 201 and right.status_code == 201, (left.text + right.text)[:300])
    lb, rb = left.json()["id"], right.json()["id"]
    rows = c.get(f"/api/v1/imports/{lb}/rows", headers=H).json()
    check("staged rows preserved", rows["total"] == 3, str(rows)[:200])
    for bid in (lb, rb):
        r = c.post(f"/api/v1/imports/{bid}/commit", json={"accept_invalid_excluded": True}, headers=H)
        check(f"commit {bid[:8]}", r.status_code == 200, r.text[:200])
    rule = c.post("/api/v1/rules", json={"name": "live-rule", "version": 1, "config": {}}, headers=H).json()
    run = c.post("/api/v1/runs", json={"rule_id": rule["id"], "left_batch_ids": [lb], "right_batch_ids": [rb]}, headers=H)
    check("reconciliation run completes", run.status_code == 201, run.text[:300])
    run = run.json(); ct = run["control_totals"]
    check("exact match matched", ct["matched_left_count"] >= 1, str(ct))
    matches = c.get(f"/api/v1/runs/{run['id']}/matches?size=500", headers=H).json()["items"]
    check("confirmed exact group exists", any(m["status"] == "CONFIRMED" for m in matches), str(matches)[:300])
    sugg = [m for m in matches if m["status"] == "SUGGESTED"]
    if sugg:
        r = c.post(f"/api/v1/matches/{sugg[0]['id']}/confirm", json={"reason": "live e2e"}, headers=RH)
        check("reviewer confirms suggestion", r.status_code == 200 and r.json()["status"] == "CONFIRMED", r.text[:200])
    excs = c.get(f"/api/v1/runs/{run['id']}/exceptions?size=500", headers=H).json()["items"]
    check("unmatched explained as exception (L3)", any(e["type"] == "UNMATCHED_LEFT" for e in excs), str(excs)[:300])
    exc = [e for e in excs if e["type"] == "UNMATCHED_LEFT"][0]
    r = c.post(f"/api/v1/exceptions/{exc['id']}/resolve", json={"resolution": "live e2e explanation", "status": "RESOLVED"}, headers=RH)
    check("exception resolved by reviewer", r.status_code == 200, r.text[:200])
    adj = c.post("/api/v1/adjustments", json={"amount": "25.00", "currency": "USD", "reason": "live e2e adj", "run_id": run["id"]}, headers=RH)
    check("adjustment created by reviewer", adj.status_code == 201, adj.text[:200])
    adj = adj.json()
    check("self-approval blocked", c.post(f"/api/v1/adjustments/{adj['id']}/approve", json={}, headers=RH).status_code == 403)
    check("owner approves adjustment", c.post(f"/api/v1/adjustments/{adj['id']}/approve", json={}, headers=H).status_code == 200)
    r = c.post(f"/api/v1/runs/{run['id']}/finalize", json={"acknowledge_open_high_exceptions": True, "acknowledge_unconfirmed_suggestions": True}, headers=H)
    check("run finalized", r.status_code == 200 and r.json()["status"] == "FINALIZED", r.text[:200])
    check("duplicate finalize rejected", c.post(f"/api/v1/runs/{run['id']}/finalize", json={}, headers=H).status_code == 409)
    exp = c.get(f"/api/v1/runs/{run['id']}/export.csv", headers=H)
    check("CSV export", exp.status_code == 200 and "group_id" in exp.text, exp.text[:200])
    v = c.get("/api/v1/audit/verify", headers=H).json()
    check("audit chain intact", v.get("ok") is True, str(v))
    ov = c.get("/api/v1/reports/overview", headers=H).json()
    check("overview has transactions", ov["total_transactions"] >= 5, str(ov)[:200])
    done()


def done():
    if FAILURES:
        print(f"\nLIVE E2E FAILED ({len(FAILURES)}): {FAILURES}")
        sys.exit(1)
    print("\nLIVE E2E: ALL CHECKS PASSED")


if __name__ == "__main__":
    main()
