import os, sys
# Use isolated temp SQLite unless TEST_DATABASE_URL (Postgres in CI) is set.
if not os.environ.get("TEST_DATABASE_URL"):
    _p = os.path.join(os.environ.get("TEMP", "."), "match_test.db")
    try: os.remove(_p)
    except OSError: pass
    os.environ["DATABASE_URL"] = f"sqlite:///{_p}"
else:
    os.environ["DATABASE_URL"] = os.environ["TEST_DATABASE_URL"]
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest
from fastapi.testclient import TestClient


@pytest.fixture(scope="session")
def client():
    from app.main import app
    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="session")
def owner(client):
    r = client.post("/api/v1/auth/register", json={
        "org_name": "Acme Test Co", "email": "owner@test.local", "password": "owner-pass-123"})
    assert r.status_code == 201, r.text
    d = r.json()
    return {"token": d["access_token"], "org_id": d["org_id"], "user_id": d["user_id"],
            "headers": {"Authorization": f"Bearer {d['access_token']}"}}


def make_user(client, owner, email, role, password="user-pass-123"):
    r = client.post("/api/v1/users", json={"email": email, "password": password, "role": role},
                    headers=owner["headers"])
    assert r.status_code == 201, r.text
    uid = r.json()["id"]
    r2 = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert r2.status_code == 200, r2.text
    return {"user_id": uid, "headers": {"Authorization": f"Bearer {r2.json()['access_token']}"},
            "email": email, "role": role}


PROFILE_CFG = {
    "column_mapping": {"external_reference": "reference", "amount": "amount", "currency": "currency",
                       "transaction_type": "type", "transaction_date": "date",
                       "fee_amount": "fee", "related_reference": "related_ref"},
    "date_format": "%Y-%m-%d", "decimal_separator": ".", "thousands_separator": ",",
    "required_columns": ["external_reference", "amount", "currency", "transaction_date"],
}


def setup_account_profile(client, auth, name="Bank"):
    r = client.post("/api/v1/accounts", json={"name": name}, headers=auth["headers"])
    assert r.status_code == 201, r.text
    acct = r.json()["id"]
    r = client.post("/api/v1/import-profiles", json={"account_id": acct, "name": f"{name} CSV", "version": 1,
                                                     "config": PROFILE_CFG}, headers=auth["headers"])
    assert r.status_code == 201, r.text
    return acct, r.json()["id"]


def upload_csv(client, auth, profile_id, acct_id, csv_text, filename="data.csv"):
    return client.post("/api/v1/imports", headers=auth["headers"],
                       data={"profile_id": profile_id, "account_id": acct_id},
                       files={"file": (filename, csv_text.encode(), "text/csv")})


def commit_import(client, auth, batch_id):
    r = client.post(f"/api/v1/imports/{batch_id}/commit", json={"accept_invalid_excluded": True},
                    headers=auth["headers"])
    assert r.status_code == 200, r.text
    return r.json()
