"""SSO (OIDC, real RS256 verification vs a local fake IdP), MFA (TOTP +
recovery codes), and Redis-transport queue tests."""
import base64, json, threading, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from conftest import commit_import, make_user, setup_account_profile, upload_csv

HEADER = "reference,amount,currency,type,date,fee,related_ref\n"


def _b64url(n: int) -> str:
    b = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


@pytest.fixture()
def fake_idp():
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.hazmat.primitives import serialization
    import jwt as pyjwt
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    priv_pem = key.private_bytes(serialization.Encoding.PEM,
                                  serialization.PrivateFormat.PKCS8,
                                  serialization.NoEncryption())
    pub = key.public_key().public_numbers()
    jwks = {"keys": [{"kty": "RSA", "kid": "test-key-1", "use": "sig", "alg": "RS256",
                      "n": _b64url(pub.n), "e": _b64url(pub.e)}]}
    state = {"nonces": {}}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _json(self, obj, code=200):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            u = urlparse(self.path)
            base = f"http://127.0.0.1:{self.server.server_port}"
            if u.path == "/.well-known/openid-configuration":
                self._json({"issuer": base, "authorization_endpoint": base + "/authorize",
                            "token_endpoint": base + "/token", "jwks_uri": base + "/jwks"})
            elif u.path == "/jwks":
                self._json(jwks)
            elif u.path == "/authorize":
                q = parse_qs(u.query)
                state["nonces"]["testcode"] = q.get("nonce", [""])[0]
                self.send_response(302)
                self.send_header("Location", f"{q['redirect_uri'][0]}?code=testcode&state={q['state'][0]}")
                self.end_headers()
            else:
                self._json({}, 404)

        def do_POST(self):
            if urlparse(self.path).path == "/token":
                length = int(self.headers.get("Content-Length", "0"))
                form = parse_qs(self.rfile.read(length).decode())
                assert form.get("grant_type", [""])[0] == "authorization_code"
                now = int(__import__("time").time())
                base = f"http://127.0.0.1:{self.server.server_port}"
                claims = {"iss": base, "aud": "test-client", "sub": "sso-subject-1",
                          "email": "sso-user@test.local", "iat": now, "exp": now + 600,
                          "nonce": state["nonces"].get("testcode", "")}
                token = pyjwt.encode(claims, priv_pem, algorithm="RS256", headers={"kid": "test-key-1"})
                self._json({"id_token": token, "access_token": "fake-access", "token_type": "Bearer"})
            else:
                self._json({}, 404)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


@pytest.fixture()
def sso_env(monkeypatch, fake_idp, owner):
    monkeypatch.setenv("SSO_ISSUER_URL", fake_idp)
    monkeypatch.setenv("SSO_CLIENT_ID", "test-client")
    monkeypatch.setenv("SSO_CLIENT_SECRET", "test-secret")
    monkeypatch.setenv("SSO_PROVIDER_NAME", "TestSSO")
    monkeypatch.setenv("SSO_DEFAULT_ORG_ID", owner["org_id"])
    monkeypatch.setenv("SSO_REDIRECT_URI", "http://testserver/api/v1/auth/sso/callback")
    import sys, os
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
    import app.main as main_mod
    main_mod._oidc_cache.update(data=None, expires=0)
    yield fake_idp
    main_mod._oidc_cache.update(data=None, expires=0)


def _sso_login_flow(client):
    r1 = client.get("/api/v1/auth/sso/login", follow_redirects=False)
    assert r1.status_code == 302, r1.text
    authorize_url = r1.headers["location"]
    r2 = httpx.get(authorize_url, follow_redirects=False, timeout=10)
    assert r2.status_code == 302, r2.text
    callback_url = r2.headers["location"]
    r3 = client.get(callback_url, follow_redirects=False)
    return r3


def test_sso_config_endpoint(client, monkeypatch):
    monkeypatch.delenv("SSO_ISSUER_URL", raising=False)
    monkeypatch.delenv("SSO_CLIENT_ID", raising=False)
    r = client.get("/api/v1/auth/sso/config")
    assert r.status_code == 200 and r.json()["enabled"] is False
    assert client.get("/api/v1/auth/sso/login", follow_redirects=False).status_code == 503


def test_sso_full_flow_provisions_and_reuses_user(client, sso_env, owner):
    assert client.get("/api/v1/auth/sso/config").json() == {"enabled": True, "provider_name": "TestSSO"}
    r3 = _sso_login_flow(client)
    assert r3.status_code == 302 and r3.headers["location"] == "/", r3.text
    me = client.get("/api/v1/auth/me")
    assert me.status_code == 200 and me.json()["email"] == "sso-user@test.local", me.text
    first_id = me.json()["id"]
    # second login: same subject -> same user, no duplicate
    r3b = _sso_login_flow(client)
    assert r3b.status_code == 302, r3b.text
    me2 = client.get("/api/v1/auth/me")
    assert me2.json()["id"] == first_id


def test_mfa_enrollment_policy(client, owner):
    import sys, os
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
    from app.security import totp_code
    email = f"enroll-{uuid.uuid4().hex[:8]}@test.local"
    u = make_user(client, owner, email, "reviewer", password="enroll-pass-123")
    try:
        r = client.patch("/api/v1/organization", json={"require_mfa": True}, headers=owner["headers"])
        assert r.status_code == 200 and r.json()["require_mfa"] is True, r.text
        login = client.post("/api/v1/auth/login", json={"email": email, "password": "enroll-pass-123"})
        assert login.status_code == 200 and login.json().get("mfa_enrollment_required") is True, login.text
        enroll_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
        # enroll-scoped token: me works and flags enrollment; data endpoints blocked
        me = client.get("/api/v1/auth/me", headers=enroll_headers)
        assert me.status_code == 200 and me.json()["mfa_enrollment_required"] is True, me.text
        assert client.get("/api/v1/transactions", headers=enroll_headers).status_code == 403
        # enroll via setup+confirm using the restricted token
        setup = client.post("/api/v1/auth/mfa/setup", json={}, headers=enroll_headers)
        assert setup.status_code == 200, setup.text
        confirm = client.post("/api/v1/auth/mfa/confirm",
                              json={"code": totp_code(setup.json()["secret"])}, headers=enroll_headers)
        assert confirm.status_code == 200, confirm.text
        # fresh login now goes through MFA gate to a full session
        login2 = client.post("/api/v1/auth/login", json={"email": email, "password": "enroll-pass-123"})
        assert login2.json().get("mfa_required") is True, login2.text
        v = client.post("/api/v1/auth/mfa/verify",
                        json={"mfa_token": login2.json()["mfa_token"], "code": totp_code(setup.json()["secret"])})
        assert v.status_code == 200, v.text
        full = {"Authorization": f"Bearer {v.json()['access_token']}"}
        assert client.get("/api/v1/transactions", headers=full).status_code == 200
    finally:
        client.patch("/api/v1/organization", json={"require_mfa": False}, headers=owner["headers"])


def test_password_reset_flow(client, owner):
    email = f"reset-{uuid.uuid4().hex[:8]}@test.local"
    make_user(client, owner, email, "reviewer", password="reset-pass-111")
    req = client.post("/api/v1/auth/password-reset/request", json={"email": email})
    assert req.status_code == 200 and req.json()["ok"] is True, req.text
    token = req.json().get("reset_token")
    assert token, req.text  # dev mode returns token for local testing; production uses email
    assert client.post("/api/v1/auth/password-reset/confirm",
                       json={"token": "wrong-token", "new_password": "reset-pass-222"}).status_code == 401
    assert client.post("/api/v1/auth/password-reset/confirm",
                       json={"token": token, "new_password": "reset-pass-222"}).status_code == 200
    assert client.post("/api/v1/auth/login", json={"email": email, "password": "reset-pass-111"}).status_code == 401
    assert client.post("/api/v1/auth/login", json={"email": email, "password": "reset-pass-222"}).status_code == 200
    # token is single-use
    assert client.post("/api/v1/auth/password-reset/confirm",
                       json={"token": token, "new_password": "reset-pass-333"}).status_code == 401


def test_audit_anchor_and_tamper_detection(client, owner):
    r = client.post("/api/v1/audit/anchor", json={}, headers=owner["headers"])
    assert r.status_code == 200, r.text
    rec = r.json()
    assert rec["seq"] >= 1 and rec["anchor_hash"]
    lst = client.get("/api/v1/audit/anchors", headers=owner["headers"])
    assert lst.status_code == 200, lst.text
    mine = [a for a in lst.json()["anchors"] if a["anchor_hash"] == rec["anchor_hash"]]
    assert mine and mine[0]["chain_valid"] is True and mine[0]["db_head_matches"] is True, lst.text
    # tamper: delete the anchored DB event -> anchor head no longer matches DB,
    # and the hash chain itself fails verification (sequence gap).
    import sys, os
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
    from app.database import SessionLocal
    from app.models import AuditEvent
    from sqlalchemy import select
    db = SessionLocal()
    ev = db.execute(select(AuditEvent).where(AuditEvent.org_id == owner["org_id"],
                                             AuditEvent.seq == rec["seq"])).scalars().first()
    db.delete(ev)
    db.commit(); db.close()
    lst2 = client.get("/api/v1/audit/anchors", headers=owner["headers"]).json()
    mine2 = [a for a in lst2["anchors"] if a["anchor_hash"] == rec["anchor_hash"]]
    assert mine2 and mine2[0]["db_head_matches"] is False, lst2
    assert client.get("/api/v1/audit/verify", headers=owner["headers"]).json()["ok"] is False


def test_mfa_setup_login_recovery_and_disable(client, owner):
    import sys, os
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
    from app.security import totp_code
    email = f"mfa-{uuid.uuid4().hex[:8]}@test.local"
    u = make_user(client, owner, email, "reviewer", password="mfa-pass-12345")
    H = u["headers"]
    setup = client.post("/api/v1/auth/mfa/setup", json={}, headers=H)
    assert setup.status_code == 200, setup.text
    secret = setup.json()["secret"]
    assert setup.json()["otpauth_uri"].startswith("otpauth://totp/")
    confirm = client.post("/api/v1/auth/mfa/confirm", json={"code": totp_code(secret)}, headers=H)
    assert confirm.status_code == 200, confirm.text
    recovery = confirm.json()["recovery_codes"]
    assert len(recovery) == 10
    # password login now demands MFA
    login = client.post("/api/v1/auth/login", json={"email": email, "password": "mfa-pass-12345"})
    assert login.status_code == 200 and login.json()["mfa_required"] is True, login.text
    mt = login.json()["mfa_token"]
    assert "access_token" not in login.json()
    # wrong code rejected
    assert client.post("/api/v1/auth/mfa/verify", json={"mfa_token": mt, "code": "000000"}).status_code == 401
    # correct TOTP works
    v = client.post("/api/v1/auth/mfa/verify", json={"mfa_token": mt, "code": totp_code(secret)})
    assert v.status_code == 200, v.text
    # recovery code works once
    login2 = client.post("/api/v1/auth/login", json={"email": email, "password": "mfa-pass-12345"})
    mt2 = login2.json()["mfa_token"]
    v2 = client.post("/api/v1/auth/mfa/verify", json={"mfa_token": mt2, "recovery_code": recovery[0]})
    assert v2.status_code == 200, v2.text
    login3 = client.post("/api/v1/auth/login", json={"email": email, "password": "mfa-pass-12345"})
    mt3 = login3.json()["mfa_token"]
    assert client.post("/api/v1/auth/mfa/verify",
                       json={"mfa_token": mt3, "recovery_code": recovery[0]}).status_code == 401  # consumed
    # disable with valid code, then password-only login works
    assert client.post("/api/v1/auth/mfa/disable", json={"code": totp_code(secret)}, headers=H).status_code == 200
    login4 = client.post("/api/v1/auth/login", json={"email": email, "password": "mfa-pass-12345"})
    assert login4.status_code == 200 and "access_token" in login4.json()


def test_redis_queue_transport_and_worker(client, owner):
    import sys, os
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
    from app.queue import RedisJobQueue
    from app.worker import process_next
    import os as _os
    if _os.environ.get("REDIS_URL"):
        # REAL Redis server (e.g. local redis-server.exe on :6399 db 15)
        import redis as _redis
        _real = _redis.Redis.from_url(_os.environ["REDIS_URL"], decode_responses=True, protocol=2)
        _real.flushdb()
        q = RedisJobQueue(client=_real)
        print("queue test against REAL redis:", _os.environ["REDIS_URL"])
    else:
        import fakeredis
        q = RedisJobQueue(client=fakeredis.FakeRedis(decode_responses=True))
    q.enqueue("job-123")
    assert q.depth() == 1
    assert q.dequeue(timeout=1) == "job-123"
    q.ack("job-123")
    assert q.depth() == 0

    # end-to-end: async run job delivered through the Redis transport to the worker
    la, lp = setup_account_profile(client, owner, "Q-L")
    ra, rp = setup_account_profile(client, owner, "Q-R")
    lb = upload_csv(client, owner, lp, la, HEADER + "Q1,10.00,USD,payment,2026-01-05,,\n").json()["id"]
    rb = upload_csv(client, owner, rp, ra, HEADER + "Q1,10.00,USD,settlement,2026-01-05,,\n").json()["id"]
    commit_import(client, owner, lb); commit_import(client, owner, rb)
    rule = client.post("/api/v1/rules", json={"name": "q-rule", "version": 1, "config": {}}, headers=owner["headers"]).json()
    r = client.post("/api/v1/runs", json={"rule_id": rule["id"], "left_batch_ids": [lb], "right_batch_ids": [rb],
                                          "async_mode": True}, headers=owner["headers"])
    assert r.status_code == 201 and r.json().get("job_id"), r.text
    q.enqueue(r.json()["job_id"])
    assert process_next(worker_id="queue-test", queue=q) is True
    run = client.get(f"/api/v1/runs/{r.json()['id']}", headers=owner["headers"]).json()
    assert run["status"] == "COMPLETED" and run["control_totals"]["matched_left_count"] == 1, run
    # Duplicate delivery (API auto-enqueue + manual enqueue, or redelivery):
    # draining the duplicate must be a harmless no-op with no duplicate groups.
    for _ in range(3):
        if q.depth() == 0:
            break
        process_next(worker_id="queue-test", queue=q)
    assert q.depth() == 0
    ms = client.get(f"/api/v1/runs/{r.json()['id']}/matches?size=500", headers=owner["headers"]).json()["items"]
    assert len(ms) == 1, ms


def test_redis_future_job_not_executed_early_and_wakeup_not_lost(client, owner):
    """A Redis wake-up for a job whose available_at is in the future must be
    delayed-requeued (not ack-discarded, not executed early), then run once
    the DB says it is due. Works on fakeredis locally / real Redis via REDIS_URL."""
    import sys, os
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
    from datetime import datetime, timedelta, timezone
    from app.database import SessionLocal
    from app.models import Job
    from app.queue import RedisJobQueue
    from app.worker import process_next
    from sqlalchemy import update
    if os.environ.get("REDIS_URL"):
        import redis as _redis
        _real = _redis.Redis.from_url(os.environ["REDIS_URL"], decode_responses=True, protocol=2)
        _real.flushdb()
        q = RedisJobQueue(client=_real)
    else:
        import fakeredis
        q = RedisJobQueue(client=fakeredis.FakeRedis(decode_responses=True))
    la, lp = setup_account_profile(client, owner, "FQ-L")
    ra, rp = setup_account_profile(client, owner, "FQ-R")
    lb = upload_csv(client, owner, lp, la, HEADER + "FQ1,10.00,USD,payment,2026-01-05,,\n").json()["id"]
    rb = upload_csv(client, owner, rp, ra, HEADER + "FQ1,10.00,USD,settlement,2026-01-05,,\n").json()["id"]
    commit_import(client, owner, lb); commit_import(client, owner, rb)
    rule = client.post("/api/v1/rules", json={"name": "fq-rule", "version": 1, "config": {}}, headers=owner["headers"]).json()
    r = client.post("/api/v1/runs", json={"rule_id": rule["id"], "left_batch_ids": [lb], "right_batch_ids": [rb],
                                          "async_mode": True}, headers=owner["headers"])
    assert r.status_code == 201, r.text
    job_id, run_id = r.json()["job_id"], r.json()["id"]
    # schedule 1h in the future (DB is authoritative)
    db = SessionLocal()
    try:
        future = datetime.now(timezone.utc) + timedelta(hours=1)
        if db.bind.dialect.name == "sqlite":
            future = future.replace(tzinfo=None)
        db.execute(update(Job).where(Job.id == job_id).values(available_at=future))
        db.commit()
    finally:
        db.close()
    q.enqueue(job_id)
    assert process_next(worker_id="fq-worker", queue=q) is True  # consumed wake-up...
    run = client.get(f"/api/v1/runs/{run_id}", headers=owner["headers"]).json()
    assert run["status"] == "RUNNING", run  # ...but NOT executed early
    # wake-up was delayed, not lost: it sits in the delayed set
    delayed = q.client.zrange("match:jobs:delayed", 0, -1)
    assert job_id in delayed, delayed
    # make it due in DB; fast-forward the delayed score by requeueing manually
    db = SessionLocal()
    try:
        past = datetime.now(timezone.utc) - timedelta(seconds=1)
        if db.bind.dialect.name == "sqlite":
            past = past.replace(tzinfo=None)
        db.execute(update(Job).where(Job.id == job_id).values(available_at=past))
        db.commit()
    finally:
        db.close()
    q.client.zrem("match:jobs:delayed", job_id)
    q.enqueue(job_id)
    assert process_next(worker_id="fq-worker", queue=q) is True
    run2 = client.get(f"/api/v1/runs/{run_id}", headers=owner["headers"]).json()
    assert run2["status"] == "COMPLETED", run2
