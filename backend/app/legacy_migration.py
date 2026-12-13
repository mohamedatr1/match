"""Controlled migration of legacy CONFIRMED groups (created before explicit
MatchAllocation records existed) into proven allocations — or explicit
unverified outcomes. Deterministic, idempotent, dry-run capable.

Usage:
  python -m app.legacy_migration            # dry-run report (writes nothing)
  python -m app.legacy_migration --apply    # backfill + record outcomes
"""
from __future__ import annotations
import argparse, hashlib, json
from decimal import Decimal

from sqlalchemy import select

from .database import SessionLocal
from .engine import _types_compatible
from .models import (LegacyMigrationOutcome, MatchAllocation, MatchDecision,
                     MatchGroup, MatchGroupMember, NormalizedTransaction)


def _checksum(txns) -> str:
    parts = "|".join(f"{t.id}:{t.signed_amount}:{t.currency}:{t.transaction_type}" for t in
                     sorted(txns, key=lambda x: x.id))
    return hashlib.sha256(parts.encode()).hexdigest()


def classify_group(db, group: MatchGroup):
    """Return (outcome, reason, left_txns, right_txns). Pure read-only."""
    members = db.execute(select(MatchGroupMember).where(
        MatchGroupMember.group_id == group.id)).scalars().all()
    left = [db.get(NormalizedTransaction, m.transaction_id) for m in members if m.side == "left"]
    right = [db.get(NormalizedTransaction, m.transaction_id) for m in members if m.side == "right"]
    if any(t is None for t in left + right) or not left or not right:
        return "ORPHANED", "member transaction missing or empty side", left, right
    if any(t.org_id != group.org_id for t in left + right):
        return "ORPHANED", "member transaction belongs to another organization", left, right
    if group.classification == "AMBIGUOUS":
        return "AMBIGUOUS_LEGACY", "candidate alternatives were confirmed wholesale; selection unprovable", left, right
    if len(left) > 1 and len(right) > 1:
        return "INVALID", f"unsupported N:M cardinality {len(left)}x{len(right)}", left, right
    currencies = {t.currency for t in left + right}
    if currencies != {group.currency}:
        return "INVALID", f"currency mismatch {sorted(currencies)} vs group {group.currency}", left, right
    for lt in left:
        for rt in right:
            if not _types_compatible(lt.transaction_type, rt.transaction_type):
                return "INVALID", f"incompatible types {lt.transaction_type} vs {rt.transaction_type}", left, right
    decision = db.execute(select(MatchDecision).where(
        MatchDecision.group_id == group.id,
        MatchDecision.action.in_(["confirm", "auto_confirm"]))).scalars().first()
    if decision is None:
        return "INSUFFICIENT_EVIDENCE", "no historical confirm/auto_confirm decision row", left, right
    left_sum = sum((t.signed_amount for t in left), Decimal(0))
    right_sum = sum((t.signed_amount for t in right), Decimal(0))
    fees = sum(((t.fee_amount or Decimal(0)) for t in left + right), Decimal(0))
    balanced = left_sum == right_sum or (
        fees > 0 and (left_sum >= 0) == (right_sum >= 0) and abs(left_sum) == abs(right_sum) + fees)
    if not balanced:
        return "INVALID", f"amounts do not balance under signed rules: left={left_sum} right={right_sum} fees={fees}", left, right
    return "VALID_LEGACY", "balanced, compatible, single-currency, decision evidence present", left, right


def migrate(db, dry_run: bool = True) -> dict:
    groups = db.execute(select(MatchGroup).where(MatchGroup.status == "CONFIRMED")
                        .order_by(MatchGroup.created_at, MatchGroup.id)).scalars().all()
    allocated_txns = {(a.run_id, a.transaction_id) for a in db.execute(select(MatchAllocation)).scalars().all()}
    recorded = {o.group_id for o in db.execute(select(LegacyMigrationOutcome)).scalars().all()}
    report = {"dry_run": dry_run, "counts": {}, "groups": [], "skipped_already_allocated": 0}

    def record(entry):
        report["counts"][entry["outcome"]] = report["counts"].get(entry["outcome"], 0) + 1
        report["groups"].append(entry)

    for g in groups:
        if g.id in recorded:
            record({"group_id": g.id, "outcome": "ALREADY_RECORDED", "reason": "outcome exists (idempotent skip)"})
            continue
        existing_allocs = db.execute(select(MatchAllocation).where(MatchAllocation.group_id == g.id)).scalars().all()
        if existing_allocs:
            report["skipped_already_allocated"] += 1
            continue
        outcome, reason, left, right = classify_group(db, g)
        txns = [t for t in left + right if t is not None]
        if outcome == "VALID_LEGACY":
            conflict = [t.id for t in txns if (g.run_id, t.id) in allocated_txns]
            if conflict:
                outcome, reason = "DUPLICATE_MEMBERSHIP", f"transactions already allocated elsewhere in run: {conflict}"
        entry = {"group_id": g.id, "outcome": outcome, "reason": reason}
        if dry_run:
            record(entry)
            continue
        try:
            with db.begin_nested():
                if outcome == "VALID_LEGACY":
                    for t, side in [(t, "left") for t in left] + [(t, "right") for t in right]:
                        db.add(MatchAllocation(org_id=g.org_id, run_id=g.run_id, group_id=g.id,
                                               transaction_id=t.id, side=side,
                                               amount=t.signed_amount, currency=t.currency))
                        allocated_txns.add((g.run_id, t.id))
                db.add(LegacyMigrationOutcome(group_id=g.id, org_id=g.org_id, outcome=outcome,
                                              reason=reason, member_checksum=_checksum(txns)))
            db.commit()
        except Exception as e:
            db.rollback()
            entry = {"group_id": g.id, "outcome": "FAILED", "reason": str(e)}
        record(entry)
    return report


def main() -> None:
    ap = argparse.ArgumentParser(description="Legacy CONFIRMED group migration")
    ap.add_argument("--apply", action="store_true", help="write allocations + outcomes (default: dry-run)")
    args = ap.parse_args()
    db = SessionLocal()
    try:
        report = migrate(db, dry_run=not args.apply)
        print(json.dumps(report, indent=2))
    finally:
        db.close()


if __name__ == "__main__":
    main()
