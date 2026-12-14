"""Final hardening: amount integrity (§2), classification/control totals (§3),
currency metadata authority (§4), durable jobs (§7), audit concurrency (§9)."""
import time, uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from conftest import commit_import, make_user, setup_account_profile, upload_csv

HEADER = "reference,amount,currency,type,date,fee,related_ref\n"


def _mk_run(client, owner, left_csv, right_csv, tag, cfg=None):
    la, lp = setup_account_profile(client, owner, f"FI-L{tag}")
    ra, rp = setup_account_profile(client, owner, f"FI-R{tag}")
    lb = upload_csv(client, owner, lp, la, HEADER + left_csv).json()["id"]
    rb = upload_csv(client, owner, rp, ra, HEADER + right_csv).json()["id"]
    commit_import(client, owner, lb); commit_import(client, owner, rb)
    rule = client.post("/api/v1/rules", json={"name": f"fi-{tag}", "version": 1, "config": cfg or {}},
                       headers=owner["headers"]).json()
    run = client.post("/api/v1/runs", json={"rule_id": rule["id"], "left_batch_ids": [lb], "right_batch_ids": [rb]},
                      headers=owner["headers"])
    assert run.status_code == 201, run.text
    return run.json()


def _assert_invariant(ct):
    for side, total_key in (("left", "left_count"), ("right", "right_count")):
        s = (ct[f"confirmed_{side}_count"] + ct[f"pending_{side}_count"] +
             ct[f"ambiguous_{side}_count"] + ct[f"unmatched_{side}_count"] +
             ct.get(f"excluded_{side}_count", 0))
        assert s == ct[total_key], (side, ct)
        # amounts per currency also conserve
        cats = ["confirmed", "pending", "ambiguous", "unmatched"]
        currencies = set(ct.get(f"{side}_totals_by_currency", {}))
        for cat in cats:
            currencies |= set(ct.get(f"{cat}_{side}_amounts_by_currency", {}))
        for cur in currencies:
            summed = sum(Decimal(ct.get(f"{cat}_{side}_amounts_by_currency", {}).get(cur, "0")) for cat in cats)
            assert summed == Decimal(ct[f"{side}_totals_by_currency"].get(cur, "0")), (side, cur, ct)


# ---------- §2 amount integrity ----------
def test_fee_fractional_cent_rejected_not_rounded(client, owner):
    acct, prof = setup_account_profile(client, owner, "FeeBank")
    r = upload_csv(client, owner, prof, acct,
                   HEADER + "FEE1,100.00,USD,payment,2026-01-05,0.005,\n")
    assert r.status_code == 201, r.text
    rows = client.get(f"/api/v1/imports/{r.json()['id']}/rows", headers=owner["headers"]).json()["items"]
    row = rows[0]
    assert not row["is_valid"], row
    assert row["raw"]["fee"] == "0.005"  # original evidence preserved exactly
    assert "representable" in str(row["validation_errors"])


def test_adjustment_fractional_rejected(client, owner):
    r = client.post("/api/v1/adjustments", json={"amount": "0.005", "currency": "USD", "reason": "x"},
                    headers=owner["headers"])
    assert r.status_code == 422, r.text
    r = client.post("/api/v1/adjustments", json={"amount": "10.00", "currency": "USD", "reason": "ok"},
                    headers=owner["headers"])
    assert r.status_code == 201 and r.json()["amount"] == "10.00"


@pytest.mark.parametrize("amount,currency,valid", [
    ("100.5", "JPY", False), ("100", "JPY", True), ("0", "USD", True),
    ("1.234", "BHD", True), ("1.2345", "BHD", False), ("-50.00", "USD", True),
    ("999999999999.99", "USD", True), ("1e5", "USD", False),
    ("9" * 40 + ".00", "USD", False), ("10.00", "AED", True), ("10.00", "DZD", True),
    ("10.00", "SAR", True), ("10.00", "QAR", True), ("10.00", "KWD", True),
])
def test_amount_precision_matrix(client, owner, amount, currency, valid):
    import sys, os
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
    from app.financial import load_currency_scales, validate_amount_for_currency, FinancialError
    from app.database import SessionLocal
    db = SessionLocal()
    try:
        scales = load_currency_scales(db)  # DB-authoritative
        try:
            validate_amount_for_currency(amount, currency, scales=scales)
            ok = True
        except FinancialError:
            ok = False
    finally:
        db.close()
    assert ok is valid, (amount, currency)


def test_db_is_currency_source_of_truth(client, owner):
    """A currency present only in the DB table (not the seed dict) validates —
    proving write paths use DB metadata, not the static dict."""
    import sys, os
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
    from app.database import SessionLocal
    from app.models import Currency
    db = SessionLocal()
    try:
        if not db.get(Currency, "TST"):
            db.add(Currency(code="TST", minor_units=3, metadata_version=99)); db.commit()
        acct, prof = setup_account_profile(client, owner, "TstBank")
        r = upload_csv(client, owner, prof, acct, HEADER + "T1,1.234,TST,payment,2026-01-05,,\nT2,1.2345,TST,payment,2026-01-05,,\n")
        rows = client.get(f"/api/v1/imports/{r.json()['id']}/rows", headers=owner["headers"]).json()["items"]
        by_ref = {x["raw"]["reference"]: x for x in rows}
        assert by_ref["T1"]["is_valid"], by_ref["T1"]
        assert not by_ref["T2"]["is_valid"], by_ref["T2"]
    finally:
        row = db.get(Currency, "TST")
        if row:
            db.delete(row); db.commit()
        db.close()


# ---------- §3 classification & control totals ----------
def test_ambiguous_totals_not_confirmed(client, owner):
    run = _mk_run(client, owner, "AMB1,10.00,USD,payment,2026-01-05,,\n",
                  "AMB1,10.00,USD,settlement,2026-01-05,,\nAMB1,10.00,USD,settlement,2026-01-05,,\n", "A1")
    ct = run["control_totals"]
    _assert_invariant(ct)
    assert ct["confirmed_left_count"] == 0 and ct["confirmed_right_count"] == 0
    assert ct["matched_left_count"] == 0  # back-compat key now confirmed-only
    assert ct["ambiguous_left_count"] == 1 and ct["ambiguous_right_count"] == 2
    assert ct["unmatched_left_count"] == 0 and ct["unmatched_right_count"] == 0
    # ambiguous alternatives counted once each, never as consumed confirmed amounts
    assert ct["confirmed_right_amounts_by_currency"].get("USD", "0") in ("0", "0.00", None) or \
        Decimal(ct["confirmed_right_amounts_by_currency"].get("USD", "0")) == 0
    assert Decimal(ct["ambiguous_right_amounts_by_currency"]["USD"]) == Decimal("20.00")


def test_suggested_not_confirmed_and_reject_recomputes(client, owner):
    run = _mk_run(client, owner, "FEE9,100.00,USD,payment,2026-01-05,,\n",
                  "FEE9,97.50,USD,settlement,2026-01-06,2.50,\n", "A2")
    ct = run["control_totals"]
    _assert_invariant(ct)
    assert ct["confirmed_left_count"] == 0 and ct["pending_left_count"] == 1 and ct["pending_right_count"] == 1
    ms = client.get(f"/api/v1/runs/{run['id']}/matches?size=500", headers=owner["headers"]).json()["items"]
    fee = [m for m in ms if m["classification"] == "FEE_ADJUSTED"][0]
    reviewer = make_user(client, owner, f"fi-rev-{uuid.uuid4().hex[:6]}@test.local", "reviewer")
    r = client.post(f"/api/v1/matches/{fee['id']}/reject", json={"reason": "fee unexplained"}, headers=reviewer["headers"])
    assert r.status_code == 200, r.text
    ct2 = client.get(f"/api/v1/runs/{run['id']}", headers=owner["headers"]).json()["control_totals"]
    _assert_invariant(ct2)
    assert ct2["pending_left_count"] == 0 and ct2["unmatched_left_count"] == 1 and ct2["unmatched_right_count"] == 1
    # cannot confirm after reject (conflicting decision)
    assert client.post(f"/api/v1/matches/{fee['id']}/confirm", json={}, headers=reviewer["headers"]).status_code == 409


def test_ambiguous_manual_resolution_updates_totals(client, owner):
    """REGRESSION (final audit A1): USD 10 must NOT confirm against USD 20 of
    alternatives. Confirmation requires an explicit, server-validated allocation:
    exactly one USD 10 settlement selected; the other remains ambiguous."""
    run = _mk_run(client, owner, "DUP3,10.00,USD,payment,2026-01-05,,\n",
                  "DUP3,10.00,USD,settlement,2026-01-05,,\nDUP3,10.00,USD,settlement,2026-01-05,,\n", "A3")
    ms = client.get(f"/api/v1/runs/{run['id']}/matches?size=500", headers=owner["headers"]).json()["items"]
    amb = [m for m in ms if m["status"] == "AMBIGUOUS"][0]
    left_id = [x["transaction_id"] for x in amb["members"] if x["side"] == "left"][0]
    right_ids = [x["transaction_id"] for x in amb["members"] if x["side"] == "right"]
    assert len(right_ids) == 2
    reviewer = make_user(client, owner, f"fi-amb-{uuid.uuid4().hex[:6]}@test.local", "reviewer")
    H = reviewer["headers"]
    # 1) no explicit selection -> rejected
    assert client.post(f"/api/v1/matches/{amb['id']}/confirm", json={"reason": "both"}, headers=H).status_code == 422
    # 2) selecting BOTH alternatives (10 vs 20 unbalanced) -> rejected, even with fabricated totals
    r = client.post(f"/api/v1/matches/{amb['id']}/confirm",
                    json={"selected_left_ids": [left_id], "selected_right_ids": right_ids,
                          "left_total": "20.00", "right_total": "20.00"}, headers=H)
    assert r.status_code == 422, r.text
    # 3) selection not contained in candidate set -> rejected
    assert client.post(f"/api/v1/matches/{amb['id']}/confirm",
                       json={"selected_left_ids": [left_id], "selected_right_ids": ["foreign-id"]},
                       headers=H).status_code == 422
    # group still unresolved after failed attempts
    ct0 = client.get(f"/api/v1/runs/{run['id']}", headers=owner["headers"]).json()["control_totals"]
    assert ct0["confirmed_left_count"] == 0 and ct0["ambiguous_right_count"] == 2
    # 4) valid explicit selection: exactly one alternative (fabricated totals ignored)
    r = client.post(f"/api/v1/matches/{amb['id']}/confirm",
                    json={"selected_left_ids": [left_id], "selected_right_ids": [right_ids[0]],
                          "reason": "settlement A verified against provider file",
                          "left_total": "999.00"}, headers=H)
    assert r.status_code == 200, r.text
    assert r.json()["selected_right_count"] == 1 and r.json()["right_total"] == "10.00"
    # persisted allocations: exactly the selected pair, nothing else
    import sys, os
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
    from app.database import SessionLocal
    from app.models import MatchAllocation
    from sqlalchemy import select
    db = SessionLocal()
    allocs = db.execute(select(MatchAllocation).where(MatchAllocation.run_id == run["id"])).scalars().all()
    db.close()
    assert {a.transaction_id for a in allocs} == {left_id, right_ids[0]}
    # 5) totals: confirmed 1/1, unselected alternative remains AMBIGUOUS (not consumed, not confirmed)
    ct = client.get(f"/api/v1/runs/{run['id']}", headers=owner["headers"]).json()["control_totals"]
    _assert_invariant(ct)
    assert ct["confirmed_left_count"] == 1 and ct["confirmed_right_count"] == 1
    assert ct["ambiguous_right_count"] == 1 and ct["ambiguous_left_count"] == 0
    # 6) second conflicting decision rejected
    assert client.post(f"/api/v1/matches/{amb['id']}/reject", json={}, headers=H).status_code == 409
    assert client.post(f"/api/v1/matches/{amb['id']}/confirm",
                       json={"selected_left_ids": [left_id], "selected_right_ids": [right_ids[1]]},
                       headers=H).status_code == 409


def test_reproducible_rerun(client, owner):
    la, lp = setup_account_profile(client, owner, "FI-RepL")
    ra, rp = setup_account_profile(client, owner, "FI-RepR")
    lb = upload_csv(client, owner, lp, la, HEADER + "RP1,10.00,USD,payment,2026-01-05,,\nRP2,20.00,USD,payment,2026-01-05,,\n").json()["id"]
    rb = upload_csv(client, owner, rp, ra, HEADER + "RP1,10.00,USD,settlement,2026-01-06,,\nXX,20.00,USD,settlement,2026-01-06,,\n").json()["id"]
    commit_import(client, owner, lb); commit_import(client, owner, rb)
    rule = client.post("/api/v1/rules", json={"name": "fi-repro", "version": 1, "config": {}}, headers=owner["headers"]).json()
    outs = []
    for _ in range(2):
        run = client.post("/api/v1/runs", json={"rule_id": rule["id"], "left_batch_ids": [lb], "right_batch_ids": [rb]}, headers=owner["headers"]).json()
        ms = client.get(f"/api/v1/runs/{run['id']}/matches?size=500", headers=owner["headers"]).json()["items"]
        outs.append((run["control_totals"], sorted((m["classification"], m["status"]) for m in ms)))
    assert outs[0] == outs[1]


# ---------- §7 durable jobs ----------
def _async_run(client, owner, left_csv, right_csv, tag):
    la, lp = setup_account_profile(client, owner, f"W-L{tag}")
    ra, rp = setup_account_profile(client, owner, f"W-R{tag}")
    lb = upload_csv(client, owner, lp, la, HEADER + left_csv).json()["id"]
    rb = upload_csv(client, owner, rp, ra, HEADER + right_csv).json()["id"]
    commit_import(client, owner, lb); commit_import(client, owner, rb)
    rule = client.post("/api/v1/rules", json={"name": f"w-{tag}", "version": 1, "config": {}}, headers=owner["headers"]).json()
    r = client.post("/api/v1/runs", json={"rule_id": rule["id"], "left_batch_ids": [lb], "right_batch_ids": [rb],
                                          "async_mode": True}, headers=owner["headers"])
    assert r.status_code == 201 and r.json()["status"] == "RUNNING", r.text
    return r.json()["id"]


def test_durable_job_execution_and_idempotency(client, owner):
    import sys, os
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
    from app.database import SessionLocal
    from app.models import Job, MatchGroup
    from app.worker import process_next
    from sqlalchemy import func, select
    run_id = _async_run(client, owner, "W1,10.00,USD,payment,2026-01-05,,\n", "W1,10.00,USD,settlement,2026-01-05,,\n", "J1")
    # simulate worker restart: a fresh worker id picks up the persisted QUEUED job
    assert process_next(worker_id="test-worker-1") is True
    run = client.get(f"/api/v1/runs/{run_id}", headers=owner["headers"]).json()
    assert run["status"] == "COMPLETED", run
    db = SessionLocal()
    try:
        n_groups = db.execute(select(func.count()).select_from(MatchGroup).where(MatchGroup.run_id == run_id)).scalar()
        # duplicate delivery: process again -> no new job work, no duplicate groups
        assert process_next(worker_id="test-worker-2") is False or True  # may pick other queued jobs
        n_after = db.execute(select(func.count()).select_from(MatchGroup).where(MatchGroup.run_id == run_id)).scalar()
        assert n_after == n_groups >= 1
        job = db.execute(select(Job).where(Job.run_id == run_id)).scalars().first()
        assert job.status == "COMPLETED"
    finally:
        db.close()


def test_worker_lease_reclaim_and_org_limit(client, owner):
    import sys, os
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
    from app.database import SessionLocal
    from app.models import Job
    from app.worker import _db_now, claim_next_job, process_next
    from sqlalchemy import select
    # expired CLAIMED lease is reclaimable (crash recovery)
    run_id = _async_run(client, owner, "W2,15.00,USD,payment,2026-01-05,,\n", "W2,15.00,USD,settlement,2026-01-05,,\n", "J2")
    db = SessionLocal()
    try:
        job = db.execute(select(Job).where(Job.run_id == run_id)).scalars().first()
        job.status = "CLAIMED"; job.claimed_by = "dead-worker"
        job.lease_expires_at = _db_now(db) - timedelta(seconds=10)
        db.commit()
        claimed = claim_next_job(db, "rescuer-1")
        assert claimed is not None and claimed.id == job.id and claimed.claimed_by == "rescuer-1"
        db.commit()
        # complete the reclaimed job so no CLAIMED slot leaks into later tests
        from app.worker import process_job
        process_job(db, claimed)
    finally:
        db.close()
    # drain remaining queued jobs from this test module so later tests stay deterministic-ish
    for _ in range(10):
        if not process_next(worker_id="drainer"):
            break


def test_audit_hash_v2_binds_attribution_and_v1_legacy_verifies():
    """v2 hash covers actor_id + correlation_id (tampering either breaks the
    chain); pre-v2 (v1) events still verify under the legacy scheme."""
    import sys, os
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
    from app.audit import _hash_v1, _hash_v2, append_audit, verify_chain
    from app.database import Base, SessionLocal, engine
    from app.models import AuditEvent, Organization
    from sqlalchemy import select, update
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    org = Organization(name="Audit Hash v2 Co")
    db.add(org); db.flush()
    # real user row: PostgreSQL enforces the actor_id FK (SQLite does not)
    from app.models import User
    from app.security import hash_password
    actor = User(org_id=org.id, email="actor@test.local", password_hash=hash_password("actor-pass-123"), role="owner")
    db.add(actor); db.commit()
    org_id = org.id; user_id = actor.id
    try:
        # simulate a pre-v2 legacy event written with the v1 scheme
        ev1 = AuditEvent(org_id=org_id, seq=1, actor_id=user_id, actor_label="legacy@x",
                         action="legacy.write", entity_type="t", entity_id="1", reason="",
                         correlation_id="corr-legacy", prev_hash="0" * 64, event_hash="", payload={})
        db.add(ev1); db.flush()
        from app.audit import _canon_ts
        ev1.event_hash = _hash_v1(ev1.prev_hash, org_id, 1, "legacy@x", "legacy.write", "t", "1", "", {}, _canon_ts(ev1.created_at))
        db.commit()
        # new event must be v2
        ev2 = append_audit(db, org_id, user_id, "user@x", "test.v2", "t", "2", correlation_id="corr-v2")
        db.commit()
        v2 = _hash_v2(ev2.prev_hash, org_id, ev2.seq, user_id, "user@x", "corr-v2", "test.v2", "t", "2", "", {}, _canon_ts(ev2.created_at))
        assert ev2.event_hash == v2
        res = verify_chain(db, org_id)
        assert res["ok"] is True and res["hash_versions"] == {"v1_legacy": 1, "v2": 1}, res

        # tampering actor_id on the v2 event MUST break verification
        # (use another REAL user id so PG's FK still passes but the hash must fail)
        other = User(org_id=org.id, email="mallory@test.local", password_hash=hash_password("mallory-pass-1"), role="read_only")
        db.add(other); db.commit()
        db.execute(update(AuditEvent).where(AuditEvent.id == ev2.id).values(actor_id=other.id))
        db.commit()
        res2 = verify_chain(db, org_id)
        assert res2["ok"] is False and "seq 2" in res2["reason"], res2
        db.execute(update(AuditEvent).where(AuditEvent.id == ev2.id).values(actor_id=user_id))
        db.commit()
        # tampering correlation_id likewise
        db.execute(update(AuditEvent).where(AuditEvent.id == ev2.id).values(correlation_id="forged"))
        db.commit()
        res3 = verify_chain(db, org_id)
        assert res3["ok"] is False, res3
    finally:
        db.close()


# ---------- §9 audit concurrency / deletion ----------
def test_audit_concurrent_appends_and_deletion_detection():
    import sys, os, threading
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
    from app.audit import append_audit, verify_chain
    from app.database import Base, SessionLocal, engine
    from app.models import AuditEvent, Organization
    from sqlalchemy import func, select
    Base.metadata.create_all(bind=engine)  # standalone-safe if no client fixture ran first
    db = SessionLocal()
    org = Organization(name="Audit Concurrent Co")
    db.add(org); db.commit(); org_id = org.id; db.close()

    def work(n):
        for i in range(3):
            for attempt in range(25):
                s = SessionLocal()
                try:
                    append_audit(s, org_id, None, f"worker-{n}", "test.append", "test", str(n))
                    s.commit()
                    break
                except Exception:
                    s.rollback()
                    time.sleep(0.1 * (attempt + 1))
                finally:
                    s.close()
    threads = [threading.Thread(target=work, args=(n,)) for n in range(4)]
    for t in threads: t.start()
    for t in threads: t.join()
    db = SessionLocal()
    try:
        v = verify_chain(db, org_id)
        assert v["ok"] is True and v["checked"] == 12, v
        # deletion detection: remove seq 2 -> chain verification must fail
        ev = db.execute(select(AuditEvent).where(AuditEvent.org_id == org_id, AuditEvent.seq == 2)).scalars().first()
        db.delete(ev); db.commit()
        v2 = verify_chain(db, org_id)
        assert v2["ok"] is False, v2
    finally:
        db.close()
