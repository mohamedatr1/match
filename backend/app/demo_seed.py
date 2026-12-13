"""Realistic synthetic demo workspace (SYNTHETIC DEMO DATA — never real banking data).

Run: python -m app.demo_seed [--reset]
Creates (via the real API): demo org + owner/reviewer/importer users, accounts with
DIFFERENT sign conventions (internal signed, provider DEBIT_POSITIVE payouts, bank
CREDIT_POSITIVE), imports samples/demo_*.csv, commits, runs reconciliation
(orders vs provider), resolves one exception, tries an invalid ambiguous
confirmation (rejected), selects a valid allocation, confirms it, creates + approves
an adjustment (maker-checker), finalizes, exports, and verifies the audit chain.
With --reset: deletes the demo org's data (cascade via ORGANIZATION row) and reseeds.
Refuses when ENVIRONMENT=production.
"""
import argparse, os, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
DEMO_EMAIL = "demo@match.local"
ORDERS_CFG = {"column_mapping": {"external_reference": "reference", "amount": "amount", "currency": "currency",
                                  "transaction_type": "type", "transaction_date": "date", "fee_amount": "fee",
                                  "related_reference": "related_ref"},
              "date_format": "%Y-%m-%d", "decimal_separator": ".", "thousands_separator": ",",
              "sign_convention": "SIGNED_AS_PROVIDED",
              "required_columns": ["external_reference", "amount", "currency", "transaction_date"]}
# Provider convention: settlements are money-IN credits already signed (+), while
# refunds are money-OUT; its export flips refund sign, so map refund x-1 only.
PROVIDER_CFG = {**ORDERS_CFG, "sign_convention": "SOURCE_SPECIFIC_MAPPING",
                "source_sign_mapping": {"payment": 1, "settlement": 1, "payout": 1, "refund": -1, "reversal": -1, "chargeback": -1}}
BANK_CFG = {**ORDERS_CFG, "sign_convention": "CREDIT_POSITIVE"}


def _reset():
    from app.database import SessionLocal
    from app.models import Organization, User
    from sqlalchemy import select
    db = SessionLocal()
    try:
        orgs = db.execute(select(Organization).where(Organization.name.like("Demo Company%"))).scalars().all()
        n = 0
        for org in orgs:
            users = db.execute(select(User).where(User.org_id == org.id)).scalars().all()
            if any(u.email == DEMO_EMAIL for u in users):
                db.execute(select(Organization).where(Organization.id == org.id)).scalars().first()
                # cascade-free schema: delete children via org-scoped tables in FK-safe order
                from app.models import (MatchAllocation, MatchCandidate, MatchDecision, MatchGroup,
                                        MatchGroupMember, ExceptionCase, Adjustment, Approval, AuditEvent,
                                        SourceRecord, NormalizedTransaction, ImportBatch, ImportProfile,
                                        ReconciliationRun, ReconciliationRule, Comment, ExportRecord,
                                        FinancialAccount, DataSource, ApiKey, Job)
                from sqlalchemy import delete
                for model in (Job, MatchAllocation, MatchCandidate, MatchDecision, MatchGroupMember,
                              ExceptionCase, Comment, Adjustment, Approval, ExportRecord, MatchGroup,
                              NormalizedTransaction, SourceRecord, ImportBatch):
                    db.execute(delete(model).where(model.org_id == org.id))
                for model in (ReconciliationRun, ReconciliationRule, ImportProfile, DataSource, FinancialAccount, ApiKey):
                    db.execute(delete(model).where(model.org_id == org.id))
                db.execute(delete(AuditEvent).where(AuditEvent.org_id == org.id))
                db.execute(delete(User).where(User.org_id == org.id))
                db.delete(org)
                n += 1
        db.commit()
        print(f"reset: removed {n} demo organization(s)")
    finally:
        db.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--reset", action="store_true", help="delete existing demo workspace first, then reseed")
    args = ap.parse_args()
    if os.environ.get("ENVIRONMENT") == "production":
        raise SystemExit("Refusing demo seed when ENVIRONMENT=production.")
    if args.reset:
        _reset()
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as c:
        r = c.post("/api/v1/auth/login", json={"email": DEMO_EMAIL, "password": "Demo-pass-123"})
        if r.status_code == 200 and not args.reset:
            print("Demo workspace already exists. Use --reset to rebuild it. Login:", DEMO_EMAIL)
            return
        r = c.post("/api/v1/auth/register", json={"org_name": "Demo Company (SYNTHETIC DEMO DATA)",
                                                  "email": DEMO_EMAIL, "password": "Demo-pass-123"})
        assert r.status_code == 201, r.text
        org_id = r.json()["org_id"]
        H = {"Authorization": f"Bearer {r.json()['access_token']}"}
        def mkuser(email, role):
            u = c.post("/api/v1/users", json={"email": email, "password": "Demo-pass-123", "role": role}, headers=H)
            assert u.status_code == 201, u.text
            t = c.post("/api/v1/auth/login", json={"email": email, "password": "Demo-pass-123"}).json()["access_token"]
            return {"Authorization": f"Bearer {t}"}
        reviewer = mkuser("reviewer@match.local", "reviewer")
        importer = mkuser("importer@match.local", "import_operator")
        batches = {}
        for acct_name, cfg, sample in [("Demo Orders", ORDERS_CFG, "demo_orders.csv"),
                                       ("Demo Gateway", PROVIDER_CFG, "demo_provider.csv"),
                                       ("Demo Bank", BANK_CFG, "demo_bank.csv")]:
            a = c.post("/api/v1/accounts", json={"name": acct_name}, headers=H).json()
            p = c.post("/api/v1/import-profiles", json={"account_id": a["id"], "name": f"{acct_name} CSV",
                                                        "version": 1, "config": cfg}, headers=H).json()
            data = (ROOT / "samples" / sample).read_bytes()
            up = c.post("/api/v1/imports", headers=importer, data={"profile_id": p["id"], "account_id": a["id"]},
                        files={"file": (sample, data, "text/csv")})
            assert up.status_code == 201, up.text
            cm = c.post(f"/api/v1/imports/{up.json()['id']}/commit", json={"accept_invalid_excluded": True}, headers=H)
            assert cm.status_code == 200, cm.text
            batches[acct_name] = up.json()["id"]
            print(f"{sample}: {up.json()['valid_rows']} valid, committed {cm.json()['created_transactions']}")
        rule = c.post("/api/v1/rules", json={"name": "demo-standard", "version": 1, "config": {}}, headers=H).json()
        run = c.post("/api/v1/runs", json={"rule_id": rule["id"], "left_batch_ids": [batches["Demo Orders"]],
                                           "right_batch_ids": [batches["Demo Gateway"]]}, headers=H)
        assert run.status_code == 201, run.text
        run = run.json()
        print("run:", run["control_totals"])
        ms = c.get(f"/api/v1/runs/{run['id']}/matches?size=500", headers=H).json()["items"]
        amb = [m for m in ms if m["status"] == "AMBIGUOUS"]
        if amb:
            g = amb[0]
            bad = c.post(f"/api/v1/matches/{g['id']}/confirm", json={"reason": "all of them"}, headers=reviewer)
            print("invalid ambiguous confirmation rejected:", bad.status_code)
            left_id = [x["transaction_id"] for x in g["members"] if x["side"] == "left"][0]
            right0 = [x["transaction_id"] for x in g["members"] if x["side"] == "right"][0]
            good = c.post(f"/api/v1/matches/{g['id']}/confirm",
                          json={"selected_left_ids": [left_id], "selected_right_ids": [right0],
                                "reason": "provider file shows first settlement"}, headers=reviewer)
            print("valid single allocation confirmed:", good.status_code)
        excs = c.get(f"/api/v1/runs/{run['id']}/exceptions?size=500", headers=H).json()["items"]
        miss = [e for e in excs if e["type"] == "UNMATCHED_LEFT"]
        if miss:
            rr = c.post(f"/api/v1/exceptions/{miss[0]['id']}/resolve",
                        json={"resolution": "Demo: order cancelled before settlement; retained for audit", "status": "RESOLVED"},
                        headers=reviewer)
            print("exception resolved:", rr.status_code)
        adj = c.post("/api/v1/adjustments", json={"amount": "45.00", "currency": "USD",
                                                  "reason": "Demo: explain cancelled order timing", "run_id": run["id"]},
                     headers=reviewer).json()
        print("adjustment approved by owner:", c.post(f"/api/v1/adjustments/{adj['id']}/approve", json={}, headers=H).status_code)
        fin = c.post(f"/api/v1/runs/{run['id']}/finalize",
                     json={"acknowledge_unconfirmed_suggestions": True, "acknowledge_open_high_exceptions": True,
                           "reason": "demo workspace"}, headers=H)
        print("finalized:", fin.status_code, fin.json().get("status"))
        exp = c.get(f"/api/v1/runs/{run['id']}/export.csv", headers=H)
        print("export:", exp.status_code, len(exp.text), "chars")
        av = c.get("/api/v1/audit/verify", headers=H).json()
        print("audit chain:", av)
        print(f"\nSYNTHETIC DEMO DATA ready. Login: {DEMO_EMAIL} / Demo-pass-123 · reviewer@match.local · importer@match.local")


if __name__ == "__main__":
    main()
