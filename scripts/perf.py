"""Measured performance probe: engine run over N synthetic pairs on SQLite.
Run: .venv\\Scripts\\python scripts\\perf.py [n]
Reports wall-clock only for the local machine used; not a capacity claim."""
import os, sys, tempfile, time, uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

if not os.environ.get("DATABASE_URL"):
    _tmp = os.path.join(tempfile.mkdtemp(), "perf.db")
    os.environ["DATABASE_URL"] = f"sqlite:///{_tmp}"
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

from app.database import Base, SessionLocal, engine  # noqa: E402
from app.models import (Organization, ReconciliationRule, ReconciliationRun,  # noqa: E402
                        FinancialAccount, NormalizedTransaction, SourceRecord, ImportBatch, User)
from app.security import hash_password  # noqa: E402
from app.engine import run_reconciliation  # noqa: E402


def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 5000
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    org = Organization(name="Perf Co"); db.add(org); db.flush()
    user = User(org_id=org.id, email="perf@test.local", password_hash=hash_password("perf-pass-123"), role="owner")
    db.add(user); db.flush()
    acct = FinancialAccount(org_id=org.id, name="PerfAcct"); db.add(acct); db.flush()
    rule = ReconciliationRule(org_id=org.id, name="perf", version=1, config={}, created_by=user.id)
    db.add(rule); db.flush()
    run = ReconciliationRun(org_id=org.id, rule_id=rule.id, created_by=user.id, status="RUNNING")
    db.add(run); db.flush()
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    left, right = [], []
    batch = ImportBatch(org_id=org.id, profile_id="x", account_id=acct.id, uploaded_by=user.id,
                        original_filename="perf.csv", stored_path="", checksum="c" * 64, file_type="csv")
    # profile FK needs a row; use a minimal profile instead
    from app.models import ImportProfile
    prof = ImportProfile(org_id=org.id, account_id=acct.id, name="perf", version=1, config={}, created_by=user.id)
    db.add(prof); db.flush()
    batch.profile_id = prof.id
    db.add(batch); db.flush()
    for i in range(n):
        src = SourceRecord(org_id=org.id, batch_id=batch.id, row_number=i + 2, raw={}, is_valid=True)
        db.add(src); db.flush()
        amt = Decimal("10.00") + Decimal(i % 97)
        lt = NormalizedTransaction(org_id=org.id, account_id=acct.id, source_record_id=src.id,
                                   import_batch_id=batch.id, external_reference=f"REF-{i}",
                                   transaction_type="payment", direction="credit", signed_amount=amt,
                                   currency="USD", original_amount_text=str(amt), transaction_at=t0)
        db.add(lt); left.append(lt)
    db.flush()
    # right side needs its own source records (unique source_record_id)
    for i in range(n):
        src = SourceRecord(org_id=org.id, batch_id=batch.id, row_number=n + i + 2, raw={}, is_valid=True)
        db.add(src); db.flush()
        amt = Decimal("10.00") + Decimal(i % 97)
        rt = NormalizedTransaction(org_id=org.id, account_id=acct.id, source_record_id=src.id,
                                   import_batch_id=batch.id, external_reference=f"REF-{i}",
                                   transaction_type="settlement", direction="credit", signed_amount=amt,
                                   currency="USD", original_amount_text=str(amt),
                                   transaction_at=t0 + timedelta(days=1))
        db.add(rt); right.append(rt)
    db.flush()
    start = time.perf_counter()
    totals = run_reconciliation(db, run, left, right, rule.config)
    elapsed = time.perf_counter() - start
    db.commit()
    print(f"n_pairs={n} elapsed_seconds={elapsed:.3f} matched_left={totals['matched_left_count']} "
          f"unmatched_left={totals['unmatched_left_count']} truncated={totals['candidate_search_truncated']}")
    print("NOTE: local SQLite probe; grouped-search phases are bounded by rule limits. Not a production capacity claim.")


if __name__ == "__main__":
    main()
