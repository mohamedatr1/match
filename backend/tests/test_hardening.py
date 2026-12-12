"""Enterprise hardening: headers, request ids, login throttling, session
revocation, cookie+CSRF auth, metrics authorization, async runs, secret policy."""
import re
import uuid

import pytest
from conftest import PROFILE_CFG, commit_import, make_user, setup_account_profile, upload_csv

HEADER = "reference,amount,currency,type,date,fee,related_ref\n"


def test_security_headers_and_request_id(client):
    r = client.get("/health")
    assert r.headers.get("x-content-type-options") == "nosniff"
    assert r.headers.get("x-frame-options") == "DENY"
    assert "default-src 'self'" in r.headers.get("content-security-policy", "")
    assert r.headers.get("x-request-id")  # generated
    r2 = client.get("/health", headers={"X-Request-ID": "req-test-123"})
    assert r2.headers.get("x-request-id") == "req-test-123"  # echoed


def test_production_secret_validation(monkeypatch):
    import sys, os
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
    from app.security import validate_runtime_secret
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("MATCH_SECRET", "short")
    with pytest.raises(RuntimeError):
        validate_runtime_secret()
    monkeypatch.setenv("MATCH_SECRET", "x" * 48)
    validate_runtime_secret()  # passes
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("MATCH_SECRET", "short")
    validate_runtime_secret()  # dev tolerated


def test_login_rate_limit(client):
    email = f"ratelimit-{uuid.uuid4().hex[:8]}@test.local"
    # unknown user -> every attempt counts as failure
    codes = []
    for _ in range(6):
        r = client.post("/api/v1/auth/login", json={"email": email, "password": "whatever-pass"})
        codes.append(r.status_code)
    assert codes[:5] == [401] * 5, codes
    assert codes[5] == 429, codes


def test_change_password_revokes_old_token(client, owner):
    u = make_user(client, owner, f"revoke-{uuid.uuid4().hex[:8]}@test.local", "reviewer", password="first-pass-123")
    old_headers = u["headers"]
    assert client.get("/api/v1/auth/me", headers=old_headers).status_code == 200
    r = client.post("/api/v1/auth/change-password",
                    json={"current_password": "first-pass-123", "new_password": "second-pass-456"},
                    headers=old_headers)
    assert r.status_code == 200, r.text
    client.cookies.clear()  # isolate bearer-only revocation (fresh cookie would legitimately authenticate same user)
    assert client.get("/api/v1/auth/me", headers=old_headers).status_code == 401  # revoked
    new_headers = {"Authorization": f"Bearer {r.json()['access_token']}"}
    assert client.get("/api/v1/auth/me", headers=new_headers).status_code == 200
    # wrong current password rejected
    assert client.post("/api/v1/auth/change-password",
                       json={"current_password": "nope-nope", "new_password": "third-pass-789"},
                       headers=new_headers).status_code == 401


def _cookie_value(resp, name):
    for sc in resp.headers.get_list("set-cookie"):
        m = re.match(rf"{name}=([^;]+)", sc)
        if m:
            return m.group(1)
    return None


def test_cookie_session_and_csrf(client):
    email = f"cookie-{uuid.uuid4().hex[:8]}@test.local"
    r = client.post("/api/v1/auth/register", json={"org_name": "Cookie Co", "email": email, "password": "cookie-pass-123"})
    assert r.status_code == 201, r.text
    session = _cookie_value(r, "match_session")
    csrf = _cookie_value(r, "match_csrf")
    assert session and csrf
    # cookie-only auth works for reads (new client = no Bearer leakage)
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as c2:
        c2.cookies.set("match_session", session)
        c2.cookies.set("match_csrf", csrf)
        assert c2.get("/api/v1/auth/me").status_code == 200
        # mutation without CSRF header -> 403
        assert c2.post("/api/v1/accounts", json={"name": "NoCsrf"}).status_code == 403
        # mutation with CSRF header -> 201
        assert c2.post("/api/v1/accounts", json={"name": "WithCsrf"},
                       headers={"X-CSRF-Token": csrf}).status_code == 201


def test_metrics_authorization(client, owner):
    r = client.get("/api/v1/system/metrics", headers=owner["headers"])
    assert r.status_code == 200 and "transactions" in r.json(), r.text
    ro = make_user(client, owner, f"met-{uuid.uuid4().hex[:8]}@test.local", "read_only")
    assert client.get("/api/v1/system/metrics", headers=ro["headers"]).status_code == 403


def test_overview_currency_totals_quantized(client, owner):
    # regression: DB NUMERIC(38,10) sums must not leak scale zeros like 1241.5000000000
    acct, prof = setup_account_profile(client, owner, "FmtBank")
    b = upload_csv(client, owner, prof, acct, HEADER + "FMT1,10.50,USD,payment,2026-01-05,,\n").json()["id"]
    commit_import(client, owner, b)
    ov = client.get("/api/v1/reports/overview", headers=owner["headers"]).json()
    usd = ov["totals_by_currency"].get("USD", "")
    assert usd.endswith(".50") or usd.endswith(".00"), ov
    assert not re.search(r"\.\d{3,}0{3,}$", usd), usd


def test_stale_bearer_falls_through_to_same_user_cookie(client):
    """Regression: legacy localStorage bearer (old token_version) must not shadow
    a valid same-user cookie session ('token revoked' refresh loop)."""
    import os as _os, sys as _sys
    _sys.path.insert(0, _os.path.join(_os.path.dirname(__file__), ".."))
    from app.security import create_token
    email = f"stale-{uuid.uuid4().hex[:8]}@test.local"
    r = client.post("/api/v1/auth/register", json={"org_name": "Stale Co", "email": email, "password": "stale-pass-123"})
    assert r.status_code == 201, r.text
    uid, org = r.json()["user_id"], r.json()["org_id"]
    stale = create_token(uid, org, "owner", token_version=999)  # revoked/future version
    other_stale = create_token(uid, org, "owner", token_version=999)
    # fresh cookie from register/login is in the session client cookies now;
    # same-user stale bearer + valid cookie -> cookie wins
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {stale}"}).status_code == 200
    # different-user stale bearer + this cookie -> still rejected
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {create_token('no-such-user', org, 'owner', 999)}"}).status_code == 401


def test_async_run_completes(client, owner):
    la, lp = setup_account_profile(client, owner, "AsyncL")
    ra, rp = setup_account_profile(client, owner, "AsyncR")
    lb = upload_csv(client, owner, lp, la, HEADER + "AS1,10.00,USD,payment,2026-01-05,,\n").json()["id"]
    rb = upload_csv(client, owner, rp, ra, HEADER + "AS1,10.00,USD,settlement,2026-01-05,,\n").json()["id"]
    commit_import(client, owner, lb); commit_import(client, owner, rb)
    rule = client.post("/api/v1/rules", json={"name": "async-rule", "version": 1, "config": {}}, headers=owner["headers"]).json()
    r = client.post("/api/v1/runs", json={"rule_id": rule["id"], "left_batch_ids": [lb],
                                          "right_batch_ids": [rb], "async_mode": True}, headers=owner["headers"])
    assert r.status_code == 201 and r.json()["status"] == "RUNNING", r.text
    assert r.json().get("job_id"), r.json()
    run_id = r.json()["id"]
    # Durable job: a worker must claim/process it (no in-process magic).
    import sys, os
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
    from app.worker import process_next
    status = None
    for _ in range(30):
        d = client.get(f"/api/v1/runs/{run_id}", headers=owner["headers"]).json()
        status = d["status"]
        if status in ("COMPLETED", "FAILED"):
            break
        process_next(worker_id="hardening-test-worker")
    assert status == "COMPLETED", d
    assert d["control_totals"]["matched_left_count"] == 1
