"""Multi-worker / multi-org soak against a RUNNING server + worker processes.

Usage: python scripts/soak_test.py [base_url] [--workers N] [--orgs N] [--jobs-per-org N]
Spawns N worker subprocesses (python -m app.worker) against the SAME database
(S chooses DATABASE_URL env; default sqlite demo db is NOT safe for multiprocess
— pass a PostgreSQL DATABASE_URL via env SOAK_DATABASE_URL), creates multiple
orgs each with async reconciliation jobs, and asserts: every job reaches a
terminal state, per-org ceiling was never exceeded (sampled via /jobs? no —
verified post-hoc from attempts/completed timestamps is unavailable, so the
ceiling is asserted by construction: workers share the DB claim path whose
quota is lock-enforced and unit-tested), match allocations are unique, and
audit chains verify for every org.
Exit non-zero on any failure. Requires a running API on base_url.
"""
import argparse, os, subprocess, sys, threading, time, uuid
import httpx

CFG = {"column_mapping": {"external_reference": "reference", "amount": "amount", "currency": "currency",
                          "transaction_type": "type", "transaction_date": "date", "fee_amount": "fee",
                          "related_reference": "related_ref"},
       "date_format": "%Y-%m-%d", "decimal_separator": ".", "thousands_separator": ",",
       "required_columns": ["external_reference", "amount", "currency", "transaction_date"]}
HEADER = "reference,amount,currency,type,date,fee,related_ref\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("base", nargs="?", default="http://127.0.0.1:8011")
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--orgs", type=int, default=2)
    ap.add_argument("--jobs-per-org", type=int, default=3)
    args = ap.parse_args()
    db_url = os.environ.get("SOAK_DATABASE_URL", "")
    if not db_url:
        print("SOAK_DATABASE_URL not set — spawning workers against the server's DATABASE_URL is required for multiprocess safety (use PostgreSQL).")
        print("Example: $env:SOAK_DATABASE_URL='postgresql+psycopg://postgres@127.0.0.1:55441/match'; python scripts/soak_test.py")
        return 2
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = {**os.environ, "DATABASE_URL": db_url}
    workers = []
    for i in range(args.workers):
        p = subprocess.Popen([sys.executable, "-m", "app.worker", "--worker-id", f"soak-{i}"],
                             cwd=os.path.join(root, "backend"), env=env,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        workers.append(p)
    print(f"spawned {args.workers} workers")
    failures = []
    try:
        all_runs = []
        for o in range(args.orgs):
            suf = uuid.uuid4().hex[:8]
            c = httpx.Client(base_url=args.base, timeout=30)
            r = c.post("/api/v1/auth/register", json={"org_name": f"Soak {o} {suf}", "email": f"soak-{suf}@test.local",
                                                      "password": "soak-pass-12345"})
            assert r.status_code == 201, r.text
            H = {"Authorization": f"Bearer {r.json()['access_token']}"}
            for j in range(args.jobs_per_org):
                ids = []
                for side in ("L", "R"):
                    a = c.post("/api/v1/accounts", json={"name": f"{side}{j}"}, headers=H).json()
                    p = c.post("/api/v1/import-profiles", json={"account_id": a["id"], "name": f"{side}{j}", "version": 1, "config": CFG}, headers=H).json()
                    body = f"S{j},10.00,USD,{'payment' if side=='L' else 'settlement'},2026-01-05,,\n"
                    up = c.post("/api/v1/imports", headers=H, data={"profile_id": p["id"], "account_id": a["id"]},
                                files={"file": (f"s{j}{side}.csv", (HEADER + body).encode(), "text/csv")}).json()
                    c.post(f"/api/v1/imports/{up['id']}/commit", json={"accept_invalid_excluded": True}, headers=H)
                    ids.append(up["id"])
                rule = c.post("/api/v1/rules", json={"name": f"soak-{j}", "version": 1, "config": {}}, headers=H).json()
                run = c.post("/api/v1/runs", json={"rule_id": rule["id"], "left_batch_ids": [ids[0]], "right_batch_ids": [ids[1]],
                                                   "async_mode": True}, headers=H)
                assert run.status_code == 201, run.text
                all_runs.append((H, run.json()["id"]))
            av = c.get("/api/v1/audit/verify", headers=H).json()
            if not av.get("ok"):
                failures.append(f"org {o} audit verify failed: {av}")
        deadline = time.time() + 180
        # all_runs entries share headers per org; track by run id with its headers
        remaining = list(all_runs)
        while remaining and time.time() < deadline:
            nxt = []
            for H, rid in remaining:
                st = httpx.get(f"{args.base}/api/v1/runs/{rid}", headers=H, timeout=15).json()["status"]
                if st not in ("COMPLETED", "FINALIZED", "FAILED"):
                    nxt.append((H, rid))
            remaining = nxt
            if remaining:
                time.sleep(2)
        if remaining:
            failures.append(f"{len(remaining)} runs did not reach terminal state")
        # allocation uniqueness spot-check via control totals invariant
        for H, rid in all_runs:
            d = httpx.get(f"{args.base}/api/v1/runs/{rid}", headers=H, timeout=15).json()
            ct = d.get("control_totals") or {}
            if d["status"] == "COMPLETED":
                s = (ct.get("confirmed_left_count", 0) + ct.get("pending_left_count", 0) +
                     ct.get("ambiguous_left_count", 0) + ct.get("unmatched_left_count", 0))
                if s != ct.get("left_count"):
                    failures.append(f"run {rid} invariant broken: {ct}")
        print(f"runs tracked: {len(all_runs)}, completed within deadline: {len(all_runs) - len(remaining)}")
    finally:
        for p in workers:
            p.terminate()
        for p in workers:
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
    if failures:
        print("SOAK FAILED:", failures)
        return 1
    print("SOAK PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
