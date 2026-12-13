"""§3 legacy CONFIRMED-group migration: only independently-provable groups get
allocations; ambiguous/unproven/conflicting history is recorded, never consumed."""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, func, select, update
from conftest import commit_import, setup_account_profile, upload_csv

HEADER = "reference,amount,currency,type,date,fee,related_ref\n"


def _scenario(client, owner, tag):
    la, lp = setup_account_profile(client, owner, f"LM-L{tag}")
    ra, rp = setup_account_profile(client, owner, f"LM-R{tag}")
    lb = upload_csv(client, owner, lp, la, HEADER + f"LG{tag},10.00,USD,payment,2026-01-05,,\n").json()["id"]
    rb = upload_csv(client, owner, rp, ra, HEADER + f"LG{tag},10.00,USD,settlement,2026-01-05,,\n").json()["id"]
    commit_import(client, owner, lb); commit_import(client, owner, rb)
    rule = client.post("/api/v1/rules", json={"name": f"lm-{tag}", "version": 1, "config": {}}, headers=owner["headers"]).json()
    run = client.post("/api/v1/runs", json={"rule_id": rule["id"], "left_batch_ids": [lb], "right_batch_ids": [rb]},
                      headers=owner["headers"]).json()
    ms = client.get(f"/api/v1/runs/{run['id']}/matches?size=500", headers=owner["headers"]).json()["items"]
    return run, ms


def _db():
    from app.database import SessionLocal
    return SessionLocal()


def _strip_allocations(run_id):
    from app.models import MatchAllocation
    db = _db()
    try:
        db.execute(delete(MatchAllocation).where(MatchAllocation.run_id == run_id))
        db.commit()
    finally:
        db.close()


def test_legacy_migration_valid_backfill_dry_run_and_idempotency(client, owner):
    from app.legacy_migration import migrate
    run, ms = _scenario(client, owner, "1")
    exact = [m for m in ms if m["status"] == "CONFIRMED"][0]
    _strip_allocations(run["id"])  # simulate pre-allocation history
    db = _db()
    try:
        dry = migrate(db, dry_run=True)
        entry = [g for g in dry["groups"] if g["group_id"] == exact["id"]]
        assert entry and entry[0]["outcome"] == "VALID_LEGACY", dry
        from app.models import LegacyMigrationOutcome, MatchAllocation
        assert db.execute(select(func.count()).select_from(MatchAllocation).where(
            MatchAllocation.run_id == run["id"])).scalar() == 0  # dry-run wrote nothing
        applied = migrate(db, dry_run=False)
        entry2 = [g for g in applied["groups"] if g["group_id"] == exact["id"]]
        assert entry2 and entry2[0]["outcome"] == "VALID_LEGACY", applied
        n = db.execute(select(func.count()).select_from(MatchAllocation).where(
            MatchAllocation.run_id == run["id"])).scalar()
        assert n == 2
        outcomes = db.execute(select(func.count()).select_from(LegacyMigrationOutcome).where(
            LegacyMigrationOutcome.group_id == exact["id"])).scalar()
        assert outcomes == 1
        # idempotent rerun: no duplicate allocations/outcomes
        again = migrate(db, dry_run=False)
        n2 = db.execute(select(func.count()).select_from(MatchAllocation).where(
            MatchAllocation.run_id == run["id"])).scalar()
        assert n2 == 2
        e3 = [g for g in again["groups"] if g["group_id"] == exact["id"]]
        assert e3 and e3[0]["outcome"] == "ALREADY_RECORDED"
    finally:
        db.close()


def test_legacy_unverified_not_counted_confirmed(client, owner):
    from app.engine import recompute_run_totals
    from app.models import ReconciliationRun
    run, ms = _scenario(client, owner, "2")
    exact = [m for m in ms if m["status"] == "CONFIRMED"][0]
    _strip_allocations(run["id"])
    # without breaking the (valid) group, totals must NOT count it confirmed:
    # legacy-unverified members are pending review, never confirmed.
    db = _db()
    try:
        r = db.get(ReconciliationRun, run["id"])
        totals = recompute_run_totals(db, r)
        db.commit()
        assert totals["confirmed_left_count"] == 0
        assert totals["pending_left_count"] == 1
    finally:
        db.close()


def test_legacy_ambiguous_and_insufficient_evidence(client, owner):
    from app.legacy_migration import migrate
    from app.models import MatchDecision, MatchGroup
    # ambiguous scenario: two identical settlements for one payment
    la, lp = setup_account_profile(client, owner, "LM-L3")
    ra, rp = setup_account_profile(client, owner, "LM-R3")
    lb = upload_csv(client, owner, lp, la, HEADER + "LA3,10.00,USD,payment,2026-01-05,,\n").json()["id"]
    rb = upload_csv(client, owner, rp, ra, HEADER + "LA3,10.00,USD,settlement,2026-01-05,,\nLA3,10.00,USD,settlement,2026-01-05,,\n").json()["id"]
    commit_import(client, owner, lb); commit_import(client, owner, rb)
    rule = client.post("/api/v1/rules", json={"name": "lm-3", "version": 1, "config": {}}, headers=owner["headers"]).json()
    run = client.post("/api/v1/runs", json={"rule_id": rule["id"], "left_batch_ids": [lb], "right_batch_ids": [rb]},
                      headers=owner["headers"]).json()
    ms = client.get(f"/api/v1/runs/{run['id']}/matches?size=500", headers=owner["headers"]).json()["items"]
    amb = [m for m in ms if m["status"] == "AMBIGUOUS"][0]
    # simulate the OLD bad behaviour: wholesale status flip to CONFIRMED, no allocations
    db = _db()
    try:
        db.execute(update(MatchGroup).where(MatchGroup.id == amb["id"]).values(status="CONFIRMED"))
        db.commit()
        report = migrate(db, dry_run=True)
        entry = [g for g in report["groups"] if g["group_id"] == amb["id"]]
        assert entry and entry[0]["outcome"] == "AMBIGUOUS_LEGACY", entry
        # and its members must not count as confirmed in recomputed totals
        from app.engine import recompute_run_totals
        from app.models import ReconciliationRun
        totals = recompute_run_totals(db, db.get(ReconciliationRun, run["id"]))
        assert totals["confirmed_left_count"] == 0 and totals["ambiguous_right_count"] == 2
        db.commit()
    finally:
        db.close()

    # insufficient evidence: valid-looking exact group with decision rows removed
    run2, ms2 = _scenario(client, owner, "4")
    exact2 = [m for m in ms2 if m["status"] == "CONFIRMED"][0]
    _strip_allocations(run2["id"])
    db = _db()
    try:
        db.execute(delete(MatchDecision).where(MatchDecision.group_id == exact2["id"]))
        db.commit()
        report2 = migrate(db, dry_run=True)
        e2 = [g for g in report2["groups"] if g["group_id"] == exact2["id"]]
        assert e2 and e2[0]["outcome"] == "INSUFFICIENT_EVIDENCE", e2
    finally:
        db.close()
