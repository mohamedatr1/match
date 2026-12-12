"""Concurrency: simultaneous confirm/finalize races must have exactly one winner
(atomic compare-and-swap updates), never two conflicting decisions."""
import threading, uuid

from fastapi.testclient import TestClient
from conftest import commit_import, make_user, setup_account_profile, upload_csv

HEADER = "reference,amount,currency,type,date,fee,related_ref\n"


def _scenario(client, owner, tag):
    la, lp = setup_account_profile(client, owner, f"C-L{tag}")
    ra, rp = setup_account_profile(client, owner, f"C-R{tag}")
    lb = upload_csv(client, owner, lp, la, HEADER + f"CC{tag},100.00,USD,payment,2026-01-05,,\n").json()["id"]
    rb = upload_csv(client, owner, rp, ra, HEADER + f"CC{tag},97.50,USD,settlement,2026-01-06,2.50,\n").json()["id"]
    commit_import(client, owner, lb); commit_import(client, owner, rb)
    rule = client.post("/api/v1/rules", json={"name": f"conc-{tag}", "version": 1, "config": {}}, headers=owner["headers"]).json()
    run = client.post("/api/v1/runs", json={"rule_id": rule["id"], "left_batch_ids": [lb], "right_batch_ids": [rb]},
                      headers=owner["headers"]).json()
    ms = client.get(f"/api/v1/runs/{run['id']}/matches?size=500", headers=owner["headers"]).json()["items"]
    return run, [m for m in ms if m["status"] == "SUGGESTED"][0]


def test_concurrent_confirm_exactly_one_winner(client, owner):
    from app.main import app
    run, group = _scenario(client, owner, "1")
    reviewer = make_user(client, owner, f"conc-rev-{uuid.uuid4().hex[:6]}@test.local", "reviewer")
    H = reviewer["headers"]
    # pre-create one client per thread (own transport/cookies)
    clients = [TestClient(app) for _ in range(6)]
    for c in clients:
        c.__enter__()
    results = []

    def race(c):
        r = c.post(f"/api/v1/matches/{group['id']}/confirm", json={"reason": "race"}, headers=H)
        results.append(r.status_code)

    threads = [threading.Thread(target=race, args=(c,)) for c in clients]
    for t in threads: t.start()
    for t in threads: t.join()
    for c in clients:
        c.__exit__(None, None, None)
    assert results.count(200) == 1, results
    assert all(s in (200, 409) for s in results), results
    final = client.get(f"/api/v1/runs/{run['id']}/matches?size=500", headers=owner["headers"]).json()["items"]
    g = [m for m in final if m["id"] == group["id"]][0]
    assert g["status"] == "CONFIRMED"
    ct = client.get(f"/api/v1/runs/{run['id']}", headers=owner["headers"]).json()["control_totals"]
    assert ct["confirmed_left_count"] == 1


def test_concurrent_finalize_exactly_one_winner(client, owner):
    from app.main import app
    run, group = _scenario(client, owner, "2")
    clients = [TestClient(app) for _ in range(6)]
    for c in clients:
        c.__enter__()
    results = []

    def race(c):
        r = c.post(f"/api/v1/runs/{run['id']}/finalize",
                   json={"acknowledge_unconfirmed_suggestions": True}, headers=owner["headers"])
        results.append(r.status_code)

    threads = [threading.Thread(target=race, args=(c,)) for c in clients]
    for t in threads: t.start()
    for t in threads: t.join()
    for c in clients:
        c.__exit__(None, None, None)
    assert results.count(200) == 1, results
    assert all(s in (200, 409) for s in results), results
    final = client.get(f"/api/v1/runs/{run['id']}", headers=owner["headers"]).json()
    assert final["status"] == "FINALIZED"
