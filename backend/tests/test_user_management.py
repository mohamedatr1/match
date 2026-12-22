"""User lifecycle management, password reset email flow, and production docs guard."""
import uuid

import pytest

from conftest import PROFILE_CFG, setup_account_profile


def _register(client, tag="um"):
    sfx = uuid.uuid4().hex[:8]
    email = f"{tag}-{sfx}@test.local"
    pw = "initial-pass-123"
    r = client.post("/api/v1/auth/register", json={
        "org_name": f"User Mgmt {sfx}", "email": email, "password": pw})
    assert r.status_code == 201, r.text
    d = r.json()
    return {"headers": {"Authorization": f"Bearer {d['access_token']}"},
            "user_id": d["user_id"], "email": email, "password": pw}


def _login(client, email, password):
    r = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _audit_actions(client, H, entity_id=None):
    items = client.get("/api/v1/audit?page=1&size=500", headers=H).json()["items"]
    return [(e["action"], e["entity_id"]) for e in items]


def test_user_update_email_role_password_deactivate_delete(client):
    owner = _register(client)
    H = owner["headers"]
    sfx = uuid.uuid4().hex[:6]
    email = f"rev-{sfx}@test.local"
    created = client.post("/api/v1/users", json={"email": email, "password": "user-pass-12345",
                                                  "role": "reviewer"}, headers=H)
    assert created.status_code == 201, created.text
    uid = created.json()["id"]
    old_token = _login(client, email, "user-pass-12345")
    assert client.get("/api/v1/auth/me", headers=old_token).status_code == 200

    new_email = f"approver-{sfx}@test.local"
    r = client.patch(f"/api/v1/users/{uid}", json={
        "email": new_email, "role": "approver", "password": "new-pass-123456"}, headers=H)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["email"] == new_email and body["role"] == "approver" and body["is_active"] is True

    # password change revokes all existing sessions; old email/password no longer works
    assert client.get("/api/v1/auth/me", headers=old_token).status_code == 401
    assert client.post("/api/v1/auth/login", json={"email": email,
                                                   "password": "user-pass-12345"}).status_code == 401
    new_token = _login(client, new_email, "new-pass-123456")
    me = client.get("/api/v1/auth/me", headers=new_token).json()
    assert me["email"] == new_email and me["role"] == "approver"

    # deactivate: session revoked immediately, login refused
    r = client.patch(f"/api/v1/users/{uid}", json={"is_active": False}, headers=H)
    assert r.status_code == 200 and r.json()["is_active"] is False
    assert client.get("/api/v1/auth/me", headers=new_token).status_code == 401
    assert client.post("/api/v1/auth/login", json={"email": new_email,
                                                   "password": "new-pass-123456"}).status_code == 401
    listed = {u["id"]: u for u in client.get("/api/v1/users", headers=H).json()}
    assert listed[uid]["is_active"] is False

    # re-activate via update, then soft-delete (deactivate) via DELETE
    assert client.patch(f"/api/v1/users/{uid}", json={"is_active": True}, headers=H).json()["is_active"] is True
    r = client.delete(f"/api/v1/users/{uid}", headers=H)
    assert r.status_code == 200, r.text
    assert r.json() == {"deleted": True, "deactivated": True, "id": uid}
    assert client.post("/api/v1/auth/login", json={"email": new_email,
                                                   "password": "new-pass-123456"}).status_code == 401
    listed = {u["id"]: u for u in client.get("/api/v1/users", headers=H).json()}
    assert listed[uid]["is_active"] is False

    actions = _audit_actions(client, H)
    assert ("user.updated", uid) in actions and ("user.deleted", uid) in actions

    # validation errors
    assert client.patch(f"/api/v1/users/{uid}", json={"role": "superadmin"}, headers=H).status_code == 422
    assert client.patch(f"/api/v1/users/{uid}", json={"email": "not-an-email"}, headers=H).status_code == 422
    clash_email = f"clash-{sfx}@test.local"
    client.post("/api/v1/users", json={"email": clash_email, "password": "user-pass-12345",
                                       "role": "reviewer"}, headers=H)
    assert client.patch(f"/api/v1/users/{uid}", json={"email": clash_email}, headers=H).status_code == 409


def test_user_management_guards_rbac_and_tenant_isolation(client):
    owner = _register(client)
    H = owner["headers"]
    sfx = uuid.uuid4().hex[:6]
    # admin user for guard checks
    admin_email = f"admin-{sfx}@test.local"
    admin_id = client.post("/api/v1/users", json={"email": admin_email, "password": "admin-pass-12345",
                                                   "role": "admin"}, headers=H).json()["id"]
    AH = _login(client, admin_email, "admin-pass-12345")
    # last active owner cannot be deactivated/deleted/demoted (even by another admin)
    assert client.patch(f"/api/v1/users/{owner['user_id']}", json={"is_active": False},
                        headers=AH).status_code == 422
    assert client.patch(f"/api/v1/users/{owner['user_id']}", json={"role": "admin"},
                        headers=AH).status_code == 422
    assert client.delete(f"/api/v1/users/{owner['user_id']}", headers=AH).status_code == 422
    # self protection
    assert client.patch(f"/api/v1/users/{owner['user_id']}", json={"is_active": False},
                        headers=H).status_code == 422
    assert client.delete(f"/api/v1/users/{owner['user_id']}", headers=H).status_code == 422
    # with a second active owner, the admin can deactivate it; then owner is again last owner
    owner2_email = f"owner2-{sfx}@test.local"
    owner2_id = client.post("/api/v1/users", json={"email": owner2_email, "password": "owner2-pass-1234",
                                                    "role": "owner"}, headers=H).json()["id"]
    r = client.patch(f"/api/v1/users/{owner2_id}", json={"is_active": False}, headers=AH)
    assert r.status_code == 200 and r.json()["is_active"] is False
    assert client.patch(f"/api/v1/users/{owner['user_id']}", json={"role": "admin"},
                        headers=AH).status_code == 422

    # read_only blocked
    ro_email = f"ro-{sfx}@test.local"
    client.post("/api/v1/users", json={"email": ro_email, "password": "readonly-pass-123",
                                       "role": "read_only"}, headers=H)
    RO = _login(client, ro_email, "readonly-pass-123")
    assert client.patch(f"/api/v1/users/{admin_id}", json={"role": "reviewer"}, headers=RO).status_code == 403
    assert client.delete(f"/api/v1/users/{admin_id}", headers=RO).status_code == 403

    # cross-tenant cannot touch users
    other = _register(client, "um-other")
    assert client.patch(f"/api/v1/users/{admin_id}", json={"role": "reviewer"},
                        headers=other["headers"]).status_code == 404
    assert client.delete(f"/api/v1/users/{admin_id}", headers=other["headers"]).status_code == 404
    # target still active in its own org
    listed = {u["id"]: u for u in client.get("/api/v1/users", headers=H).json()}
    assert listed[admin_id]["role"] == "admin" and listed[admin_id]["is_active"] is True


def test_password_reset_email_starttls_and_link(monkeypatch):
    import app.main as m
    calls = {}

    class FakeSMTP:
        def __init__(self, host, port, timeout=None, context=None):
            calls["init"] = (host, port, timeout)
        def ehlo(self):
            calls["ehlo"] = calls.get("ehlo", 0) + 1
        def starttls(self, context=None):
            calls["starttls"] = context is not None
        def login(self, user, password):
            calls["login"] = (user, password)
        def send_message(self, msg):
            calls["msg"] = msg
        def quit(self):
            calls["quit"] = True

    import smtplib as _smtplib
    monkeypatch.setattr(_smtplib, "SMTP", FakeSMTP)
    monkeypatch.setenv("SMTP_HOST", "smtp.example.test")
    monkeypatch.setenv("SMTP_PORT", "587")
    monkeypatch.setenv("SMTP_SECURITY", "starttls")
    monkeypatch.setenv("SMTP_USER", "mailer@example.test")
    monkeypatch.setenv("SMTP_PASSWORD", "smtp-secret")
    monkeypatch.setenv("SMTP_FROM", "Match <no-reply@example.test>")
    monkeypatch.setenv("APP_BASE_URL", "https://match.mbattari.com")
    m._send_reset_email("client@example.test", "TOKEN_ABC")
    assert calls["init"][:2] == ("smtp.example.test", 587)
    assert calls["starttls"] is True
    assert calls["login"] == ("mailer@example.test", "smtp-secret")
    msg = calls["msg"]
    assert msg["To"] == "client@example.test" and "Match password reset" in msg["Subject"]
    body = msg.get_content()
    assert "https://match.mbattari.com/?reset_token=TOKEN_ABC" in body
    # missing SMTP_HOST raises (caller logs; request endpoint still returns generic ok)
    monkeypatch.delenv("SMTP_HOST")
    with pytest.raises(RuntimeError):
        m._send_reset_email("client@example.test", "TOKEN_ABC")


def test_password_reset_request_and_confirm_invalidate_sessions(client):
    owner = _register(client, "um-reset")
    H = owner["headers"]
    r = client.post("/api/v1/auth/password-reset/request", json={"email": owner["email"]})
    assert r.status_code == 200 and r.json()["ok"] is True
    token = r.json().get("reset_token")  # development convenience; production emails it
    assert token
    c = client.post("/api/v1/auth/password-reset/confirm",
                    json={"token": token, "new_password": "brand-new-pass-123"})
    assert c.status_code == 200, c.text
    # old token revoked, old password fails, new password works
    assert client.get("/api/v1/auth/me", headers=H).status_code == 401
    assert client.post("/api/v1/auth/login", json={"email": owner["email"],
                                                   "password": owner["password"]}).status_code == 401
    assert client.post("/api/v1/auth/login", json={"email": owner["email"],
                                                   "password": "brand-new-pass-123"}).status_code == 200
    # token is single-use
    assert client.post("/api/v1/auth/password-reset/confirm",
                       json={"token": token, "new_password": "another-pass-12345"}).status_code == 401
    # invalid token rejected; unknown email still returns generic ok
    assert client.post("/api/v1/auth/password-reset/request",
                       json={"email": "nobody@example.test"}).status_code == 200
    assert client.post("/api/v1/auth/password-reset/confirm",
                       json={"token": "nope", "new_password": "another-pass-12345"}).status_code == 401


def test_docs_disabled_when_environment_production():
    import app.main as m
    assert m.DOCS_ENABLED is True  # tests run in development
    assert m.docs_enabled("production") is False
    assert m.docs_enabled("production", "1") is True   # explicit override
    assert m.docs_enabled("development") is True
    assert m.docs_enabled("production", "false") is False
