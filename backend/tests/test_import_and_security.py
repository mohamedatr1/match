import io, zipfile
import pytest
from conftest import make_user, setup_account_profile, upload_csv, commit_import

HEADER = "reference,amount,currency,type,date,fee,related_ref\n"


def test_csv_import_commit_and_original_preserved(client, owner):
    acct, prof = setup_account_profile(client, owner, "ImpBank")
    csv_text = HEADER + "TX1,100.00,USD,payment,2026-01-05,1.50,\n" + \
               "TX2,notanumber,USD,payment,2026-01-05,,\n" + \
               "TX3,50.00,USD,payment,2026-01-06,,\n"
    r = upload_csv(client, owner, prof, acct, csv_text)
    assert r.status_code == 201, r.text
    b = r.json()
    assert b["total_rows"] == 3 and b["valid_rows"] == 2 and b["invalid_rows"] == 1
    rows = client.get(f"/api/v1/imports/{b['id']}/rows", headers=owner["headers"]).json()
    invalid = [x for x in rows["items"] if not x["is_valid"]]
    assert invalid and "notanumber" in str(invalid[0]["raw"])
    out = commit_import(client, owner, b["id"])
    assert out["created_transactions"] == 2
    txns = client.get("/api/v1/transactions", headers=owner["headers"]).json()
    tx1 = [t for t in txns["items"] if t["external_reference"] == "TX1"][0]
    assert tx1["original_amount_text"] == "100.00" and tx1["signed_amount"] == "100.00"
    # duplicate upload (same checksum) rejected
    r2 = upload_csv(client, owner, prof, acct, csv_text)
    assert r2.status_code == 409


def test_decimal_comma_profile_and_bad_currency(client, owner):
    acct, prof = setup_account_profile(client, owner, "CommaBank")
    # re-create profile with comma decimal config via direct API (version 2)
    cfg = {"column_mapping": {"external_reference": "reference", "amount": "amount", "currency": "currency",
                              "transaction_type": "type", "transaction_date": "date", "fee_amount": "fee",
                              "related_reference": "related_ref"},
           "date_format": "%Y-%m-%d", "decimal_separator": ",", "thousands_separator": ".",
           "required_columns": ["external_reference", "amount", "currency", "transaction_date"]}
    r = client.post("/api/v1/import-profiles", json={"account_id": acct, "name": "EU CSV", "version": 2, "config": cfg},
                    headers=owner["headers"])
    prof2 = r.json()["id"]
    csv_text = HEADER + 'EU1,"1.234,56",EUR,payment,2026-01-05,,\nEU2,10.00,ZZZ,payment,2026-01-05,,\n'
    r = upload_csv(client, owner, prof2, acct, csv_text)
    assert r.status_code == 201, r.text
    rows = client.get(f"/api/v1/imports/{r.json()['id']}/rows", headers=owner["headers"]).json()["items"]
    eu1 = [x for x in rows if x["raw"].get("reference") == "EU1"][0]
    assert eu1["is_valid"], eu1
    eu2 = [x for x in rows if x["raw"].get("reference") == "EU2"][0]
    assert not eu2["is_valid"]


def test_xlsx_import_and_formula_rejection(client, owner):
    acct, prof = setup_account_profile(client, owner, "XlsxBank")
    from openpyxl import Workbook
    buf = io.BytesIO()
    wb = Workbook(); ws = wb.active
    ws.append(["reference", "amount", "currency", "type", "date", "fee", "related_ref"])
    ws.append(["X1", 42.50, "USD", "payment", "2026-01-05", None, None])
    wb.save(buf)
    r = client.post("/api/v1/imports", headers=owner["headers"],
                    data={"profile_id": prof, "account_id": acct},
                    files={"file": ("book.xlsx", buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})
    assert r.status_code == 201, r.text
    assert r.json()["valid_rows"] == 1
    # formula cell workbook -> row flagged invalid, not executed/evaluated
    buf2 = io.BytesIO()
    wb2 = Workbook(); ws2 = wb2.active
    ws2.append(["reference", "amount", "currency", "type", "date", "fee", "related_ref"])
    ws2.append(["X2", "=1+1", "USD", "payment", "2026-01-05", None, None])
    wb2.save(buf2)
    r2 = client.post("/api/v1/imports", headers=owner["headers"],
                     data={"profile_id": prof, "account_id": acct},
                     files={"file": ("formula.xlsx", buf2.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})
    rows = client.get(f"/api/v1/imports/{r2.json()['id']}/rows", headers=owner["headers"]).json()["items"]
    assert rows and not rows[0]["is_valid"] and "formula" in str(rows[0]["validation_errors"]).lower()


def test_zip_bomb_and_bad_files_rejected(client, owner):
    acct, prof = setup_account_profile(client, owner, "EvilBank")
    r = upload_csv(client, owner, prof, acct, "x" * 100, "evil.exe")
    assert r.status_code == 422
    # zip disguised as xlsx without workbook part
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("big.txt", "A" * 10_000_000)
    r = client.post("/api/v1/imports", headers=owner["headers"],
                    data={"profile_id": prof, "account_id": acct},
                    files={"file": ("fake.xlsx", buf.getvalue(), "application/xlsx")})
    assert r.status_code == 422


def test_cross_tenant_isolation(client, owner):
    # second org cannot see first org's transactions/batches
    r = client.post("/api/v1/auth/register", json={"org_name": "Other Co", "email": "other@test.local",
                                                    "password": "other-pass-123"})
    other = {"headers": {"Authorization": f"Bearer {r.json()['access_token']}"}}
    txns = client.get("/api/v1/transactions", headers=other["headers"]).json()
    assert txns["total"] == 0
    batches = client.get("/api/v1/imports", headers=other["headers"]).json()
    assert batches["total"] == 0
    # guessing a UUID from org1 must 404
    mine = client.get("/api/v1/imports", headers=owner["headers"]).json()
    if mine["total"]:
        bid = mine["items"][0]["id"]
        assert client.get(f"/api/v1/imports/{bid}", headers=other["headers"]).status_code == 404


def test_unauthenticated_and_readonly_blocked(client, owner):
    client.cookies.clear()  # drop cookie sessions left by earlier tests
    assert client.get("/api/v1/transactions").status_code == 401
    ro = make_user(client, owner, "ro@test.local", "read_only")
    acct, _ = setup_account_profile(client, owner, "RoBank")
    r = client.post("/api/v1/accounts", json={"name": "Nope"}, headers=ro["headers"])
    assert r.status_code == 403


def test_export_formula_injection_escaped(client, owner):
    from app.main import safe_csv_cell
    assert safe_csv_cell("=cmd|' /C calc'!A0") .startswith("'")
    assert safe_csv_cell("+2+2").startswith("'")
    assert safe_csv_cell("-2+2").startswith("'")
    assert safe_csv_cell("@SUM(A1:A9)").startswith("'")
    assert safe_csv_cell("normal text") == "normal text"
    assert safe_csv_cell("-120.00") == "-120.00"
    assert safe_csv_cell("-3200.00") == "-3200.00"
    assert safe_csv_cell("-1,234.56") == "-1,234.56"
    assert safe_csv_cell("-120.00 DZD").startswith("'")  # text, not purely numeric


def test_audit_chain_and_tamper_detection(client, owner):
    r = client.get("/api/v1/audit/verify", headers=owner["headers"])
    assert r.status_code == 200 and r.json()["ok"] is True, r.text
    # tamper: mutate a stored event payload directly -> verification must fail
    import sys, os
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
    from app.database import SessionLocal
    from app.models import AuditEvent
    from sqlalchemy import select
    db = SessionLocal()
    ev = db.execute(select(AuditEvent).where(AuditEvent.org_id == owner["org_id"])
                    .order_by(AuditEvent.seq.desc())).scalars().first()
    ev.reason = "TAMPERED"
    db.commit(); db.close()
    r2 = client.get("/api/v1/audit/verify", headers=owner["headers"])
    assert r2.json()["ok"] is False  # tamper detected; do not "fix" — fresh DB per session in CI


def test_maker_checker_import_and_adjustment(client, owner):
    op = make_user(client, owner, "op1@test.local", "import_operator")
    acct, prof = setup_account_profile(client, owner, "MCBank")
    r = upload_csv(client, op, prof, acct, HEADER + "MC1,10.00,USD,payment,2026-01-05,,\n")
    bid = r.json()["id"]
    # same user (non-admin uploader) cannot commit own import
    r2 = client.post(f"/api/v1/imports/{bid}/commit", json={"accept_invalid_excluded": True}, headers=op["headers"])
    assert r2.status_code == 403
    # owner (admin) can
    assert client.post(f"/api/v1/imports/{bid}/commit", json={"accept_invalid_excluded": True},
                       headers=owner["headers"]).status_code == 200
    # adjustment self-approval blocked
    rev = make_user(client, owner, "rev1@test.local", "reviewer")
    adj = client.post("/api/v1/adjustments", json={"amount": "5.00", "currency": "USD", "reason": "test adj"},
                      headers=rev["headers"]).json()
    assert client.post(f"/api/v1/adjustments/{adj['id']}/approve", json={}, headers=rev["headers"]).status_code == 403
    assert client.post(f"/api/v1/adjustments/{adj['id']}/approve", json={}, headers=owner["headers"]).status_code == 200
