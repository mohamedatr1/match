"""Load + concurrency probe against a RUNNING Match server.

Usage: python scripts/load_test.py [base_url]   (default http://127.0.0.1:8011)
Measures concurrent read latency (p50/p95/max) and verifies race invariants:
exactly one winner for simultaneous match-confirm and run-finalize calls.
Exit non-zero if a race invariant fails.
"""
import sys, threading, time, uuid
import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8011"
SUF = uuid.uuid4().hex[:8]
CFG = {"column_mapping": {"external_reference": "reference", "amount": "amount", "currency": "currency",
                          "transaction_type": "type", "transaction_date": "date", "fee_amount": "fee",
                          "related_reference": "related_ref"},
       "date_format": "%Y-%m-%d", "decimal_separator": ".", "thousands_separator": ",",
       "required_columns": ["external_reference", "amount", "currency", "transaction_date"]}
HEADER = "reference,amount,currency,type,date,fee,related_ref\n"
failures = []


def check(name, ok, extra=""):
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  {extra}"))
    if not ok:
        failures.append(name)


def main():
    c = httpx.Client(base_url=BASE, timeout=30)
    r = c.post("/api/v1/auth/register", json={"org_name": f"Load {SUF}", "email": f"load-{SUF}@test.local",
                                             "password": "load-pass-12345"})
    assert r.status_code == 201, r.text
    H = {"Authorization": f"Bearer {r.json()['access_token']}"}
    # reviewer for confirmations
    c.post("/api/v1/users", json={"email": f"load-rev-{SUF}@test.local", "password": "load-rev-12345", "role": "reviewer"}, headers=H)
    RH = {"Authorization": f"Bearer {c.post('/api/v1/auth/login', json={'email': f'load-rev-{SUF}@test.local', 'password': 'load-rev-12345'}).json()['access_token']}"}

    def setup(tag, left_csv, right_csv):
        ids = []
        for name, csv_text in (("L", left_csv), ("R", right_csv)):
            a = c.post("/api/v1/accounts", json={"name": f"{name}{tag}"}, headers=H).json()
            p = c.post("/api/v1/import-profiles", json={"account_id": a["id"], "name": f"{name}{tag}", "version": 1, "config": CFG}, headers=H).json()
            up = c.post("/api/v1/imports", headers=H, data={"profile_id": p["id"], "account_id": a["id"]},
                        files={"file": (f"{tag}{name}.csv", (HEADER + csv_text).encode(), "text/csv")}).json()
            c.post(f"/api/v1/imports/{up['id']}/commit", json={"accept_invalid_excluded": True}, headers=H)
            ids.append(up["id"])
        rule = c.post("/api/v1/rules", json={"name": f"load-{tag}", "version": 1, "config": {}}, headers=H).json()
        run = c.post("/api/v1/runs", json={"rule_id": rule["id"], "left_batch_ids": [ids[0]], "right_batch_ids": [ids[1]]}, headers=H).json()
        ms = c.get(f"/api/v1/runs/{run['id']}/matches?size=500", headers=H).json()["items"]
        return run, ms

    # --- concurrent read latency ---
    latencies, errors = [], []
    lock = threading.Lock()

    def read_once():
        t0 = time.perf_counter()
        try:
            with httpx.Client(base_url=BASE, timeout=30, headers=H) as cc:
                resp = cc.get("/api/v1/reports/overview")
            with lock:
                latencies.append((time.perf_counter() - t0) * 1000)
                if resp.status_code != 200:
                    errors.append(resp.status_code)
        except Exception as e:
            with lock:
                errors.append(str(e))

    threads = [threading.Thread(target=read_once) for _ in range(60)]
    t0 = time.time()
    for t in threads: t.start()
    for t in threads: t.join()
    wall = time.time() - t0
    latencies.sort()
    p50 = latencies[len(latencies) // 2] if latencies else -1
    p95 = latencies[int(len(latencies) * 0.95)] if latencies else -1
    print(f"reads: n={len(latencies)} errors={len(errors)} wall={wall:.1f}s p50={p50:.0f}ms p95={p95:.0f}ms max={latencies[-1]:.0f}ms" if latencies else "reads: none")
    check("60 concurrent reads all 200", len(latencies) == 60 and not errors, str(errors[:3]))

    # --- confirm race ---
    run, ms = setup("C1", "LC1,100.00,USD,payment,2026-01-05,,\n", "LC1,97.50,USD,settlement,2026-01-06,2.50,\n")
    group = [m for m in ms if m["status"] == "SUGGESTED"][0]
    codes = []
    def confirm_race():
        with httpx.Client(base_url=BASE, timeout=30, headers=RH) as cc:
            codes.append(cc.post(f"/api/v1/matches/{group['id']}/confirm", json={"reason": "race"}).status_code)
    ts = [threading.Thread(target=confirm_race) for _ in range(8)]
    for t in ts: t.start()
    for t in ts: t.join()
    check("confirm race: exactly one winner", codes.count(200) == 1 and all(s in (200, 409) for s in codes), str(codes))

    # --- finalize race ---
    run2, _ms2 = setup("C2", "LC2,10.00,USD,payment,2026-01-05,,\n", "LC2,10.00,USD,settlement,2026-01-05,,\n")
    codes2 = []
    def finalize_race():
        with httpx.Client(base_url=BASE, timeout=30, headers=H) as cc:
            codes2.append(cc.post(f"/api/v1/runs/{run2['id']}/finalize",
                                  json={"acknowledge_unconfirmed_suggestions": True,
                                        "acknowledge_open_high_exceptions": True}).status_code)
    ts = [threading.Thread(target=finalize_race) for _ in range(8)]
    for t in ts: t.start()
    for t in ts: t.join()
    check("finalize race: exactly one winner", codes2.count(200) == 1 and all(s in (200, 409) for s in codes2), str(codes2))
    final = c.get(f"/api/v1/runs/{run2['id']}", headers=H).json()
    check("run FINALIZED once", final["status"] == "FINALIZED", final["status"])

    print("\nLOAD TEST:", "FAILED " + str(failures) if failures else "ALL CHECKS PASSED")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
