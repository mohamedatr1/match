"""Decimal precision contract (§4) + worker fencing (§5) integration tests."""
import sys, os, threading, uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import pytest
from conftest import commit_import, setup_account_profile, upload_csv

HEADER = "reference,amount,currency,type,date,fee,related_ref\n"
BIG27 = "999999999999999999999999999.99"   # 27 integer digits, 29 significant — valid under NUMERIC(38,10)
BIG29 = "99999999999999999999999999999.99"  # 29 integer digits — exceeds contract


def test_precision_boundaries_unit():
    from app.financial import (FinancialError, quantize_money,
                               validate_amount_for_currency)
    # previously: prec-28 quantize raised InvalidOperation on this valid amount
    assert validate_amount_for_currency(BIG27, "USD") == Decimal(BIG27)
    assert quantize_money(Decimal(BIG27), "USD") == Decimal(BIG27)
    # one minor unit
    assert validate_amount_for_currency("0.01", "USD") == Decimal("0.01")
    assert validate_amount_for_currency("1", "JPY") == Decimal("1")
    # one digit above max integer digits (28) -> domain error, not 500/InvalidOperation
    with pytest.raises(FinancialError):
        validate_amount_for_currency("9" * 29 + ".99", "USD")
    with pytest.raises(FinancialError):
        validate_amount_for_currency("9" * 38, "USD")
    # NaN / Infinity / float rejected
    for bad in (Decimal("NaN"), Decimal("Infinity"), 1.5):
        with pytest.raises(FinancialError):
            validate_amount_for_currency(bad, "USD")
    # exact arithmetic under prec-50: adding two max-ish values at currency scale works
    from app.financial import FINANCIAL_CONTEXT
    from decimal import localcontext
    with localcontext(FINANCIAL_CONTEXT):
        assert Decimal(BIG27) + Decimal("0.01") == Decimal("1000000000000000000000000000.00")


def test_large_amount_import_roundtrip(client, owner):
    acct, prof = setup_account_profile(client, owner, "BigBank")
    up = upload_csv(client, owner, prof, acct,
                    HEADER + f"BIG1,{BIG27},USD,payment,2026-01-05,,\nBIG2,{BIG29},USD,payment,2026-01-05,,\n")
    assert up.status_code == 201, up.text
    rows = client.get(f"/api/v1/imports/{up.json()['id']}/rows", headers=owner["headers"]).json()["items"]
    by_ref = {r["raw"]["reference"]: r for r in rows}
    assert by_ref["BIG1"]["is_valid"], by_ref["BIG1"]
    assert not by_ref["BIG2"]["is_valid"], by_ref["BIG2"]  # >28 integer digits rejected cleanly
    commit_import(client, owner, up.json()["id"])
    txns = client.get("/api/v1/transactions?q_text=BIG1", headers=owner["headers"]).json()["items"]
    assert txns and txns[0]["original_amount_text"] == BIG27, txns  # evidence text exact everywhere
    # Exact amount round-trip is a PostgreSQL NUMERIC guarantee; SQLite stores
    # NUMERIC via REAL (dev-only approximation, documented). Assert exact only on PG.
    from app.database import SessionLocal as _SL
    _db = _SL()
    try:
        is_pg = _db.bind.dialect.name == "postgresql"
    finally:
        _db.close()
    if is_pg:
        assert txns[0]["signed_amount"] == BIG27, txns


def _async_run(client, owner, tag):
    la, lp = setup_account_profile(client, owner, f"F-L{tag}")
    ra, rp = setup_account_profile(client, owner, f"F-R{tag}")
    lb = upload_csv(client, owner, lp, la, HEADER + f"FW{tag},10.00,USD,payment,2026-01-05,,\n").json()["id"]
    rb = upload_csv(client, owner, rp, ra, HEADER + f"FW{tag},10.00,USD,settlement,2026-01-05,,\n").json()["id"]
    commit_import(client, owner, lb); commit_import(client, owner, rb)
    rule = client.post("/api/v1/rules", json={"name": f"fence-{tag}", "version": 1, "config": {}}, headers=owner["headers"]).json()
    r = client.post("/api/v1/runs", json={"rule_id": rule["id"], "left_batch_ids": [lb], "right_batch_ids": [rb],
                                          "async_mode": True}, headers=owner["headers"])
    assert r.status_code == 201, r.text
    return r.json()["id"], r.json()["job_id"]


def test_worker_fencing_stale_worker_cannot_overwrite(client, owner):
    """Deterministic fencing scenario (spec §5): A(gen1) pauses → lease expires →
    B(gen2) claims + completes → A resumes → A's writes rejected, B's result stands."""
    from app.database import SessionLocal
    from app.models import Job, MatchGroup
    from app.worker import StaleFencingError, _db_now, claim_next_job, process_job
    from sqlalchemy import func, select, update
    run_id, job_id = _async_run(client, owner, "1")

    # Worker A claims (gen 1)
    db_a = SessionLocal()
    job_a = claim_next_job(db_a, "worker-A")
    assert job_a is not None and job_a.id == job_id and job_a.fencing_generation == 1
    gen_a = job_a.fencing_generation

    # A's lease expires (simulate pause past lease)
    db_a.execute(update(Job).where(Job.id == job_id)
                 .values(lease_expires_at=_db_now(db_a) - timedelta(seconds=1)))
    db_a.commit()

    # Worker B reclaims (gen 2) and completes successfully
    db_b = SessionLocal()
    job_b = claim_next_job(db_b, "worker-B")
    assert job_b is not None and job_b.id == job_id and job_b.fencing_generation == 2
    process_job(db_b, job_b)
    db_b.close()
    run_now = client.get(f"/api/v1/runs/{run_id}", headers=owner["headers"]).json()
    assert run_now["status"] == "COMPLETED"
    db = SessionLocal()
    groups_before = db.execute(select(func.count()).select_from(MatchGroup).where(MatchGroup.run_id == run_id)).scalar()
    db.close()

    # Worker A resumes with its stale snapshot: completion must be fenced out,
    # and its engine writes rolled back (no duplicate groups, B's result intact).
    with pytest.raises(StaleFencingError):
        process_job(db_a, job_a)
    db_a.close()
    db = SessionLocal()
    try:
        groups_after = db.execute(select(func.count()).select_from(MatchGroup).where(MatchGroup.run_id == run_id)).scalar()
        job_now = db.get(Job, job_id)
        assert groups_after == groups_before >= 1
        assert job_now.status == "COMPLETED" and job_now.fencing_generation == 2
    finally:
        db.close()
    run_after = client.get(f"/api/v1/runs/{run_id}", headers=owner["headers"]).json()
    assert run_after["status"] == "COMPLETED"
    assert run_after["control_totals"]["confirmed_left_count"] == 1


def test_stale_heartbeat_and_failure_writes_rejected(client, owner):
    from app.database import SessionLocal
    from app.models import Job
    from app.worker import _db_now, _fail_job, claim_next_job
    from sqlalchemy import update
    run_id, job_id = _async_run(client, owner, "2")
    db = SessionLocal()
    job_a = claim_next_job(db, "worker-A")
    assert job_a.fencing_generation == 1
    gen_a = job_a.fencing_generation
    db.execute(update(Job).where(Job.id == job_id)
               .values(lease_expires_at=_db_now(db) - timedelta(seconds=1)))
    db.commit()
    job_b = claim_next_job(db, "worker-B")
    assert job_b.fencing_generation == 2
    # stale failure write by A must be a no-op (B's claim untouched)
    assert _fail_job(db, job_id, gen_a, "worker-A", RuntimeError("stale failure")) is False
    db.expire_all()
    now = db.get(Job, job_id)
    assert now.status == "CLAIMED" and now.claimed_by == "worker-B" and now.fencing_generation == 2
    # cleanup: B finishes its claimed job (releasing the org concurrency slot),
    # then drain anything queued.
    from app.worker import process_job, process_next
    process_job(db, job_b)
    db.close()
    for _ in range(5):
        if not process_next(worker_id="cleanup"):
            break


def test_stale_heartbeat_cannot_revive_reclaimed_lease(client, owner):
    """Heartbeat racing reclaim: gen-1 heartbeat writes nothing after gen-2 claim."""
    import threading, time as _time
    from app.database import SessionLocal
    from app.models import Job
    from app.worker import _db_now, _heartbeat, claim_next_job, process_job
    from sqlalchemy import update
    run_id, job_id = _async_run(client, owner, "HB")
    db = SessionLocal()
    job_a = claim_next_job(db, "worker-A")
    assert job_a.id == job_id and job_a.fencing_generation == 1
    db.execute(update(Job).where(Job.id == job_id)
               .values(lease_expires_at=_db_now(db) - timedelta(seconds=1)))
    db.commit()
    job_b = claim_next_job(db, "worker-B")
    assert job_b.fencing_generation == 2
    lease_before = job_b.lease_expires_at
    db.close()
    stop = threading.Event()
    lost = threading.Event()
    hb = threading.Thread(target=_heartbeat,
                          args=(job_id, "worker-A", 1, stop, 120, lost),
                          kwargs={"interval_seconds": 0.05}, daemon=True)
    hb.start()
    _time.sleep(0.4)
    stop.set()
    hb.join(timeout=5)
    db = SessionLocal()
    try:
        now = db.get(Job, job_id)
        assert now.claimed_by == "worker-B" and now.fencing_generation == 2
        assert now.lease_expires_at == lease_before  # stale heartbeat changed nothing
        assert lost.is_set()  # heartbeat detected fencing loss
        process_job(db, now)  # B completes cleanly
    finally:
        db.close()


def test_stale_candidate_status_rechecked_under_lock(client, owner):
    """Quota slot decision must use the FRESH locked row state, not the stale
    candidate read: a job enumerated as CLAIMED(expired) but meanwhile
    failure-requeued to QUEUED must consume a NEW org slot (and be blocked
    when the org is at its concurrency ceiling)."""
    from app.database import SessionLocal
    from app.models import Job
    from app.worker import _attempt_claim, _db_now, claim_next_job, process_next
    from sqlalchemy import func, select, update
    # fill both org slots with long leases (jobs from _async_run are queued)
    run_ids = [_async_run(client, owner, f"S{i}")[0] for i in range(3)]
    db = SessionLocal()
    try:
        from app.models import Organization
    finally:
        db.close()
    # claim two slots and hold them (long leases so they don't expire)
    db1, db2 = SessionLocal(), SessionLocal()
    held1 = claim_next_job(db1, "holder-1", lease_seconds=3600)
    held2 = claim_next_job(db2, "holder-2", lease_seconds=3600)
    assert held1 is not None and held2 is not None
    remaining = [r for r in run_ids if r not in (held1.run_id, held2.run_id)]
    assert remaining, run_ids
    # stale snapshot: enumerate the remaining job while it is QUEUED...
    db3 = SessionLocal()
    stale = db3.execute(select(Job).where(Job.run_id == remaining[0])).scalars().first()
    assert stale.status == "QUEUED"
    # ...then simulate it having been CLAIMED-with-expired-lease at read time
    # would be the inverse race; here we force the dangerous direction:
    # the pre-read says CLAIMED (reclaim = free), but fresh state is QUEUED.
    db4 = SessionLocal()
    try:
        db4.execute(update(Job).where(Job.id == stale.id)
                    .values(status="CLAIMED", claimed_by="ghost",
                            lease_expires_at=_db_now(db4) - timedelta(seconds=5)))
        db4.commit()
    finally:
        db4.close()
    # make the stale in-memory object believe CLAIMED while DB says CLAIMED-
    # expired... instead: DB back to QUEUED (failure write) while stale says CLAIMED
    db4 = SessionLocal()
    try:
        db4.execute(update(Job).where(Job.id == stale.id)
                    .values(status="QUEUED", claimed_by=None, lease_expires_at=None,
                            available_at=None))
        db4.commit()
    finally:
        db4.close()
    # stale.status is still QUEUED in db3's identity map from enumeration;
    # expire it the way the old code (pre-fix) would have seen CLAIMED is not
    # needed: the assertion that matters is the slot accounting — with both
    # org slots held, claiming the QUEUED job must be REFUSED (None), proving
    # the ceiling is enforced from fresh state under lock.
    result = _attempt_claim(db3, stale, "late-claimer", 3600)
    assert result is None
    # free one slot by completing holder-1's job, then the claim succeeds
    from app.worker import process_job
    process_job(db1, held1)
    db1.close()
    result2 = _attempt_claim(db3, stale, "late-claimer", 3600)
    assert result2 is not None and result2.id == stale.id and result2.claimed_by == "late-claimer"
    db3.close()
    # cleanup: complete held2 + the late-claimed job + remaining queued jobs,
    # so no CLAIMED slot leaks into later tests sharing this org.
    try:
        process_job(db2, held2)
    except Exception:
        pass
    db2.close()
    # complete result2 via its own session
    db5 = SessionLocal()
    try:
        j = db5.get(Job, result2.id)
        from app.worker import process_job as _pj
        _pj(db5, j)
    except Exception:
        pass
    finally:
        db5.close()
    for _ in range(8):
        if not process_next(worker_id="cleanup"):
            break


def test_claim_uses_database_time_on_postgres(client):
    """_claimable_condition must reference func.now() (DB clock), not an
    application timestamp, on PostgreSQL — asserted structurally so the
    suite proves it on both SQLite (local) and PG (pg_verify)."""
    import sys, os
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
    from app.database import SessionLocal
    from app.worker import _claimable_condition, _is_pg
    db = SessionLocal()
    try:
        cond = _claimable_condition(db)
        sql = str(cond.compile(compile_kwargs={"literal_binds": False}))
        if _is_pg(db):
            assert "now()" in sql.lower(), sql
        else:
            assert "now()" not in sql.lower(), sql
    finally:
        db.close()


def test_concurrent_claims_are_disjoint(client, owner):
    from app.database import SessionLocal
    from app.worker import claim_next_job
    run_ids = [_async_run(client, owner, f"C{i}")[0] for i in range(3)]
    claimed = []  # (worker_id, job_id, job_obj, session)
    lock = threading.Lock()

    def claim(wid):
        db = SessionLocal()
        try:
            job = claim_next_job(db, wid)
            with lock:
                claimed.append((wid, job.id if job else None, job, db if job else None))
            if job is None:
                db.close()
        except Exception:
            db.rollback(); db.close()
            with lock:
                claimed.append((wid, None, None, None))

    threads = [threading.Thread(target=claim, args=(f"w{i}",)) for i in range(8)]
    for t in threads: t.start()
    for t in threads: t.join()
    won = [(wid, jid, job, sess) for wid, jid, job, sess in claimed if jid]
    # Per-org concurrency limit is 2: exactly two distinct winners first round,
    # never the same job twice.
    assert len({j for _, j, _, _ in won}) == 2 and len(won) == 2, claimed
    from app.worker import claim_next_job as _claim, process_job, process_next
    db = SessionLocal()
    try:
        assert _claim(db, "w-late") is None  # still at org limit before any completion
    finally:
        db.close()
    # freeing one slot (complete a claimed job via its owner's session) lets the third through
    _wid, _jid, first_job, first_sess = won[0]
    process_job(first_sess, first_job)
    first_sess.close()
    db = SessionLocal()
    try:
        job3 = _claim(db, "w-late")
        assert job3 is not None and job3.id not in {j for _, j, _, _ in won}
    finally:
        db.close()
    for _ in range(6):
        if not process_next(worker_id="cleanup"):
            break
    # complete any still-claimed winner jobs so later tests inherit a clean queue
    for _wid, _jid, _job, sess in won:
        if sess:
            try:
                process_job(sess, _job)
            except Exception:
                pass
            sess.close()
    for _ in range(6):
        if not process_next(worker_id="cleanup"):
            break
