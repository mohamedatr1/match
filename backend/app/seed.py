"""Demo seed: synthetic data only. Run from backend/:  python -m app.seed
Creates org owner demo@match.local / Demo-pass-123 (change/delete for any real use),
accounts, import profiles, imports samples/*.csv, commits, and runs one reconciliation.
Idempotent-ish: if the demo user exists it prints credentials and exits."""
import os, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main():
    if os.environ.get("ENVIRONMENT") == "production":
        raise SystemExit("Refusing to seed demo credentials when ENVIRONMENT=production. "
                         "Create the owner via POST /api/v1/auth/register instead.")
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as c:
        r = c.post("/api/v1/auth/login", json={"email": "demo@match.local", "password": "Demo-pass-123"})
        if r.status_code == 200:
            print("Demo org already seeded. Login: demo@match.local / Demo-pass-123")
            return
        r = c.post("/api/v1/auth/register", json={"org_name": "Demo Company (synthetic)",
                                                  "email": "demo@match.local", "password": "Demo-pass-123"})
        assert r.status_code == 201, r.text
        H = {"Authorization": f"Bearer {r.json()['access_token']}"}
        cfg = {"column_mapping": {"external_reference": "reference", "amount": "amount", "currency": "currency",
                                  "transaction_type": "type", "transaction_date": "date", "fee_amount": "fee",
                                  "related_reference": "related_ref"},
               "date_format": "%Y-%m-%d", "decimal_separator": ".", "thousands_separator": ",",
               "required_columns": ["external_reference", "amount", "currency", "transaction_date"]}
        batches = {}
        for acct_name, sample in [("Demo Orders", "orders.csv"), ("Demo Provider", "provider_settlement.csv"),
                                  ("Demo Bank", "bank_statement.csv")]:
            a = c.post("/api/v1/accounts", json={"name": acct_name}, headers=H).json()
            p = c.post("/api/v1/import-profiles", json={"account_id": a["id"], "name": f"{acct_name} CSV",
                                                        "version": 1, "config": cfg}, headers=H).json()
            data = (ROOT / "samples" / sample).read_bytes()
            up = c.post("/api/v1/imports", headers=H, data={"profile_id": p["id"], "account_id": a["id"]},
                        files={"file": (sample, data, "text/csv")})
            assert up.status_code == 201, up.text
            bid = up.json()["id"]
            cm = c.post(f"/api/v1/imports/{bid}/commit", json={"accept_invalid_excluded": True}, headers=H)
            assert cm.status_code == 200, cm.text
            batches[acct_name] = bid
            print(f"{sample}: {up.json()['valid_rows']} valid, {up.json()['invalid_rows']} invalid, committed {cm.json()['created_transactions']}")
        rule = c.post("/api/v1/rules", json={"name": "demo-standard", "version": 1, "config": {}}, headers=H).json()
        run = c.post("/api/v1/runs", json={"rule_id": rule["id"], "left_batch_ids": [batches["Demo Orders"]],
                                           "right_batch_ids": [batches["Demo Provider"]]}, headers=H)
        assert run.status_code == 201, run.text
        print("Demo reconciliation:", run.json()["control_totals"])
        print("\nLogin: demo@match.local / Demo-pass-123  (synthetic demo only — change before any real deployment)")


if __name__ == "__main__":
    main()
