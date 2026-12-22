from __future__ import annotations
import hashlib, hmac, io, json, logging, os, re, secrets, time, uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from fastapi import (Depends, FastAPI, File, Form, HTTPException, Query, Request,
                     Response, UploadFile, status)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse, RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete as sa_delete, func, or_, select, update as sa_update
from sqlalchemy.orm import Session

from .audit import append_audit, correlation_id_var, verify_chain
from .database import Base, SessionLocal, engine, get_db
from .engine import (ENGINE_VERSION, _types_compatible, has_refund_intent, recompute_run_totals,
                     run_reconciliation)
from .financial import (CURRENCY_MINOR_UNITS, FinancialError, currency_metadata_version,
                        quantize_money, validate_amount_for_currency)
from .importer import (ImportFailure, commit_batch, extract_rows, sniff_and_validate_file,
                       store_original, validate_and_normalize_preview)
from .models import (Adjustment, ApiKey, Approval, AuditAnchor, AuditEvent, Comment, Currency,
                     DataSource, ExceptionCase, ExportRecord, FinancialAccount,
                     ImportBatch, ImportProfile, Job, MatchAllocation, MatchCandidate, MatchDecision,
                     MatchGroup, MatchGroupMember, NormalizedTransaction,
                     Organization, PasswordResetToken, RateLimitEvent,
                     ReconciliationRule, ReconciliationRun, SourceRecord, User)
from .security import (TOKEN_TTL_SECONDS, create_token, decrypt_secret, encrypt_secret,
                       generate_recovery_codes, generate_totp_secret, hash_api_key,
                       hash_password, hash_recovery_code, make_mfa_token, new_api_key,
                       sign_data, totp_verify, validate_runtime_secret, verify_data,
                       verify_password, verify_token)

ROLES = {"owner", "admin", "import_operator", "reconciliation_operator", "reviewer", "approver", "auditor", "read_only"}
ADMIN_ROLES = {"owner", "admin"}
WRITE_ROLES = ADMIN_ROLES | {"import_operator", "reconciliation_operator", "reviewer", "approver"}
DECIDE_ROLES = ADMIN_ROLES | {"reviewer", "approver"}

ENVIRONMENT_NAME = os.environ.get("ENVIRONMENT", "development")


def docs_enabled(env_name: str | None = None, raw: str | None = None) -> bool:
    env_name = (env_name if env_name is not None else os.environ.get("ENVIRONMENT", "development")).strip().lower()
    if raw is None:
        raw = os.environ.get("ENABLE_API_DOCS", "0" if env_name == "production" else "1")
    return str(raw).strip().lower() not in ("0", "false", "no", "off")


DOCS_ENABLED = docs_enabled(ENVIRONMENT_NAME)

app = FastAPI(title="Match API", version="1.0.0",
              description="Financial reconciliation and data-integrity platform. Exact Decimal arithmetic; deterministic matching; maker-checker approvals; hash-chained audit.",
              docs_url="/docs" if DOCS_ENABLED else None,
              redoc_url="/redoc" if DOCS_ENABLED else None,
              openapi_url="/openapi.json" if DOCS_ENABLED else None)

# Optional error monitoring (enabled only when SENTRY_DSN is configured).
try:
    _sentry_dsn = os.environ.get("SENTRY_DSN", "").strip()
    if _sentry_dsn:
        import sentry_sdk
        sentry_sdk.init(dsn=_sentry_dsn, environment=ENVIRONMENT_NAME,
                        traces_sample_rate=float(os.environ.get("SENTRY_TRACES_SAMPLE_RATE", "0") or 0),
                        send_default_pii=False)
except Exception as _sentry_exc:  # monitoring must never break the API
    logging.getLogger("match").warning("Sentry init skipped: %s", _sentry_exc)
app.add_middleware(CORSMiddleware, allow_origins=os.environ.get("CORS_ORIGINS", "http://localhost:5174").split(","),
                   allow_credentials=True, allow_methods=["*"], allow_headers=["*"])

logger = logging.getLogger("match")


@app.middleware("http")
async def security_logging_middleware(request: Request, call_next):
    rid = request.headers.get("X-Request-ID") or uuid.uuid4().hex
    cv_token = correlation_id_var.set(rid)
    started = time.perf_counter()
    try:
        response = await call_next(request)
    finally:
        correlation_id_var.reset(cv_token)
    response.headers["X-Request-ID"] = rid
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "same-origin"
    if request.url.path not in ("/docs", "/openapi.json", "/redoc"):
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; font-src 'self' data:; connect-src 'self'")
    logger.info("%s %s -> %s (%.1f ms) rid=%s", request.method, request.url.path,
                response.status_code, (time.perf_counter() - started) * 1000, rid)
    return response


@app.on_event("startup")
def startup():
    validate_runtime_secret()
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        # Controlled metadata initialization: insert any missing ISO currencies,
        # never overwrite existing (possibly newer-versioned) rows.
        existing = {r.code for r in db.execute(select(Currency)).scalars().all()}
        for code, minor in CURRENCY_MINOR_UNITS.items():
            if code not in existing:
                db.add(Currency(code=code, minor_units=minor, metadata_version=1))
        db.commit()
    finally:
        db.close()


# ---------- helpers ----------
def money_str(v, currency=None):
    if v is None:
        return None
    d = Decimal(v)
    if currency:
        try:
            d = quantize_money(d, currency)
        except Exception:
            pass
    return format(d, "f")


def txn_dict(t: NormalizedTransaction):
    return {"id": t.id, "external_reference": t.external_reference,
            "transaction_type": t.transaction_type, "direction": t.direction,
            "signed_amount": money_str(t.signed_amount, t.currency), "currency": t.currency,
            "original_amount_text": t.original_amount_text,
            "transaction_at": t.transaction_at.isoformat() if t.transaction_at else None,
            "fee_amount": money_str(t.fee_amount, t.currency), "net_settlement_amount": money_str(t.net_settlement_amount, t.currency),
            "related_reference": t.related_reference, "account_id": t.account_id,
            "memo": getattr(t, "memo", None), "counterparty": getattr(t, "counterparty", None),
            "import_batch_id": t.import_batch_id, "source_record_id": t.source_record_id,
            "duplicate_candidate": t.duplicate_candidate,
            "source_direction_raw": getattr(t, "source_direction_raw", None),
            "sign_convention": getattr(t, "sign_convention", None),
            "normalization_evidence": getattr(t, "normalization_evidence", {}) or {}}


def _user_from_payload(payload: dict, db: Session) -> User:
    user = db.get(User, payload.get("sub", ""))
    if not user or not user.is_active:
        raise HTTPException(401, "inactive user")
    if user.org_id != payload.get("org"):
        raise HTTPException(401, "token org mismatch")
    if int(payload.get("ver", 1)) != int(getattr(user, "token_version", 1) or 1):
        raise HTTPException(401, "token revoked (credentials changed); sign in again")
    return user


CSRF_EXEMPT_PATHS = {"/api/v1/auth/login", "/api/v1/auth/register"}
ENROLL_ALLOWED_PATHS = {
    "/api/v1/auth/me", "/api/v1/auth/logout", "/api/v1/auth/change-password",
    "/api/v1/auth/sso/config", "/api/v1/auth/mfa/setup", "/api/v1/auth/mfa/confirm",
    "/api/v1/auth/mfa/disable", "/api/v1/auth/mfa/verify",
}


def _enforce_enroll_scope(request: Request, scope: str | None) -> None:
    if scope == "enroll" and request.url.path not in ENROLL_ALLOWED_PATHS:
        raise HTTPException(403, "MFA enrollment required: complete authenticator setup in Settings first")


def get_current_user(request: Request, db: Session = Depends(get_db)):
    api_key = request.headers.get("X-API-Key")
    if api_key:
        rec = db.execute(select(ApiKey).where(ApiKey.key_hash == hash_api_key(api_key),
                                              ApiKey.revoked_at.is_(None))).scalar_one_or_none()
        if not rec:
            raise HTTPException(401, "invalid api key")
        user = db.get(User, rec.user_id)
        if not user or not user.is_active:
            raise HTTPException(401, "inactive user")
        return user
    auth = request.headers.get("Authorization", "")
    bearer_sub = None
    if auth.startswith("Bearer "):
        payload = verify_token(auth[7:])
        if payload:
            try:
                user = _user_from_payload(payload, db)
                _enforce_enroll_scope(request, payload.get("scope"))
                return user
            except HTTPException:
                # Stale/revoked bearer (e.g. legacy localStorage token from before
                # cookie auth): fall through to a same-user cookie session below.
                bearer_sub = payload.get("sub")
        # invalid/expired bearer: fall through to cookie if present, else 401 below
    # Browser cookie session (HttpOnly) + double-submit CSRF on mutations.
    cookie_token = request.cookies.get("match_session")
    if cookie_token:
        payload = verify_token(cookie_token)
        if not payload:
            raise HTTPException(401, "invalid or expired session")
        if bearer_sub and bearer_sub != payload.get("sub"):
            raise HTTPException(401, "token revoked (credentials changed); sign in again")
        user = _user_from_payload(payload, db)
        if request.method not in ("GET", "HEAD", "OPTIONS") and request.url.path not in CSRF_EXEMPT_PATHS:
            provided = request.headers.get("X-CSRF-Token", "")
            expected = request.cookies.get("match_csrf", "")
            if not expected or not provided or not hmac.compare_digest(provided, expected):
                raise HTTPException(403, "CSRF token missing or invalid")
        _enforce_enroll_scope(request, payload.get("scope"))
        return user
    raise HTTPException(401, "missing credentials")


def _set_auth_cookies(response: Response, token: str) -> None:
    secure = os.environ.get("ENVIRONMENT", "development") == "production"
    response.set_cookie("match_session", token, httponly=True, samesite="lax",
                        path="/", max_age=TOKEN_TTL_SECONDS, secure=secure)
    response.set_cookie("match_csrf", secrets.token_urlsafe(24), httponly=False,
                        samesite="lax", path="/", max_age=TOKEN_TTL_SECONDS, secure=secure)


def _clear_auth_cookies(response: Response) -> None:
    response.delete_cookie("match_session", path="/")
    response.delete_cookie("match_csrf", path="/")


def require_role(user: User, allowed: set[str]):
    if user.role not in allowed:
        raise HTTPException(403, f"role {user.role} not permitted")


def org_or_404(db, org_id, model, label="resource"):
    obj = db.get(model, org_id) if isinstance(model, type) else None
    return obj


def scoped(db, model, org_id, id_value):
    obj = db.execute(select(model).where(model.id == id_value, model.org_id == org_id)).scalar_one_or_none()
    if not obj:
        raise HTTPException(404, "not found in your organization")
    return obj


def scoped_active(db, model, org_id, id_value):
    """Same as scoped(), but treats soft-deleted rows as not found."""
    obj = scoped(db, model, org_id, id_value)
    if getattr(obj, "deleted_at", None) is not None:
        raise HTTPException(404, "not found in your organization")
    return obj


def paginate(q, page: int, size: int):
    total = q.order_by(None).count()
    items = q.offset((page - 1) * size).limit(size).all()
    return {"items": items, "total": total, "page": page, "size": size}


# ---------- system ----------
@app.get("/health")
def health():
    return {"status": "ok", "service": "match", "version": "1.0.0"}


@app.get("/ready")
def ready(db: Session = Depends(get_db)):
    try:
        db.execute(select(func.count()).select_from(Organization))
        return {"status": "ready", "database": "ok"}
    except Exception as e:
        raise HTTPException(503, f"database not ready: {e}")


# ---------- auth / org / users ----------
class RegisterIn(BaseModel):
    org_name: str = Field(min_length=1, max_length=200)
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=10, max_length=200)


class LoginIn(BaseModel):
    email: str
    password: str


@app.post("/api/v1/auth/register", status_code=201)
def register(body: RegisterIn, response: Response, db: Session = Depends(get_db)):
    if "@" not in body.email:
        raise HTTPException(422, "invalid email")
    existing = db.execute(select(User).where(User.email == body.email)).scalar_one_or_none()
    if existing:
        raise HTTPException(409, "email already registered")
    org = Organization(name=body.org_name, require_separation_of_duties=True, require_import_approval=True)
    db.add(org); db.flush()
    user = User(org_id=org.id, email=body.email.lower(), password_hash=hash_password(body.password), role="owner")
    db.add(user); db.flush()
    append_audit(db, org.id, user.id, user.email, "org.registered", "organization", org.id)
    db.commit()
    token = create_token(user.id, org.id, user.role, user.token_version)
    _set_auth_cookies(response, token)
    return {"access_token": token, "token_type": "bearer", "org_id": org.id, "user_id": user.id, "role": user.role}


# DB-backed login throttling (shared across app instances; events pruned opportunistically).
_LOGIN_WINDOW_SECONDS = 300
_LOGIN_MAX_FAILURES = 5


def _login_key(email: str) -> str:
    return hashlib.sha256(email.lower().encode()).hexdigest()


def _login_is_limited(db, key: str) -> bool:
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=_LOGIN_WINDOW_SECONDS)
    n = db.execute(select(func.count()).select_from(RateLimitEvent).where(
        RateLimitEvent.key_hash == key, RateLimitEvent.created_at >= cutoff)).scalar()
    return bool(n and n >= _LOGIN_MAX_FAILURES)


def _record_login_failure(db, key: str) -> None:
    db.add(RateLimitEvent(key_hash=key))
    db.commit()


def _issue_token(db, user: User):
    """Full token, or enroll-scoped token when the org requires MFA and the
    user has not enrolled yet. Returns (token, enrollment_required)."""
    org = db.get(Organization, user.org_id)
    if org is not None and getattr(org, "require_mfa", False) and not getattr(user, "totp_enabled", False):
        return create_token(user.id, user.org_id, user.role, user.token_version, scope="enroll"), True
    return create_token(user.id, user.org_id, user.role, user.token_version), False


@app.post("/api/v1/auth/login")
def login(body: LoginIn, response: Response, db: Session = Depends(get_db)):
    key = _login_key(body.email)
    if _login_is_limited(db, key):
        raise HTTPException(429, "too many failed login attempts; retry in a few minutes")
    user = db.execute(select(User).where(User.email == body.email.lower())).scalar_one_or_none()
    if not user or not verify_password(body.password, user.password_hash):
        _record_login_failure(db, key)
        raise HTTPException(401, "invalid credentials")
    if not user.is_active:
        raise HTTPException(401, "user inactive")
    db.execute(sa_delete(RateLimitEvent).where(RateLimitEvent.key_hash == key))
    db.commit()
    if getattr(user, "totp_enabled", False):
        return {"mfa_required": True, "mfa_token": make_mfa_token(user.id)}
    token, enroll_required = _issue_token(db, user)
    _set_auth_cookies(response, token)
    return {"access_token": token, "token_type": "bearer",
            "org_id": user.org_id, "user_id": user.id, "role": user.role,
            "mfa_enrollment_required": enroll_required}


class ChangePasswordIn(BaseModel):
    current_password: str
    new_password: str = Field(min_length=10, max_length=200)


@app.post("/api/v1/auth/change-password")
def change_password(body: ChangePasswordIn, response: Response,
                    db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if not verify_password(body.current_password, user.password_hash):
        raise HTTPException(401, "current password incorrect")
    user.password_hash = hash_password(body.new_password)
    user.token_version = int(user.token_version or 1) + 1  # revokes every prior token/session
    append_audit(db, user.org_id, user.id, user.email, "auth.password_changed", "user", user.id)
    db.commit()
    token = create_token(user.id, user.org_id, user.role, user.token_version)
    _set_auth_cookies(response, token)
    return {"access_token": token, "token_type": "bearer", "org_id": user.org_id,
            "user_id": user.id, "role": user.role}


@app.post("/api/v1/auth/logout")
def logout(response: Response, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    user.token_version = int(user.token_version or 1) + 1  # revoke all sessions incl. API tokens
    append_audit(db, user.org_id, user.id, user.email, "auth.logout", "user", user.id)
    db.commit()
    _clear_auth_cookies(response)
    return {"ok": True}


# ---------- MFA (TOTP + recovery codes) ----------
class MfaVerifyIn(BaseModel):
    mfa_token: str
    code: str | None = None
    recovery_code: str | None = None


@app.post("/api/v1/auth/mfa/verify")
def mfa_verify(body: MfaVerifyIn, response: Response, db: Session = Depends(get_db)):
    payload = verify_data(body.mfa_token)
    if not payload or payload.get("purpose") != "mfa":
        raise HTTPException(401, "invalid or expired MFA token; sign in again")
    user = db.get(User, payload.get("sub", ""))
    if not user or not user.is_active or not user.totp_enabled or not user.totp_secret_enc:
        raise HTTPException(401, "MFA not enabled for this user")
    ok = False
    if body.recovery_code:
        h = hash_recovery_code(body.recovery_code)
        hashes = list(user.recovery_code_hashes or [])
        if h in hashes:
            hashes.remove(h)
            user.recovery_code_hashes = hashes
            ok = True
    elif body.code and totp_verify(decrypt_secret(user.totp_secret_enc), body.code):
        ok = True
    if not ok:
        raise HTTPException(401, "invalid MFA code")
    append_audit(db, user.org_id, user.id, user.email, "auth.mfa_verified", "user", user.id)
    db.commit()
    token = create_token(user.id, user.org_id, user.role, user.token_version)
    _set_auth_cookies(response, token)
    return {"access_token": token, "token_type": "bearer", "org_id": user.org_id,
            "user_id": user.id, "role": user.role}


@app.post("/api/v1/auth/mfa/setup")
def mfa_setup(response: Response, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if user.totp_enabled:
        raise HTTPException(409, "MFA already enabled; disable it first to reset")
    secret = generate_totp_secret()
    user.totp_secret_enc = encrypt_secret(secret)
    append_audit(db, user.org_id, user.id, user.email, "auth.mfa_setup_started", "user", user.id)
    db.commit()
    from urllib.parse import quote
    uri = (f"otpauth://totp/Match:{quote(user.email)}?secret={secret}"
           f"&issuer=Match&algorithm=SHA1&digits=6&period=30")
    return {"secret": secret, "otpauth_uri": uri}


class MfaConfirmIn(BaseModel):
    code: str


@app.post("/api/v1/auth/mfa/confirm")
def mfa_confirm(body: MfaConfirmIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if not user.totp_secret_enc:
        raise HTTPException(400, "run MFA setup first")
    if not totp_verify(decrypt_secret(user.totp_secret_enc), body.code):
        raise HTTPException(401, "invalid code")
    codes = generate_recovery_codes()
    user.totp_enabled = True
    user.recovery_code_hashes = [hash_recovery_code(c) for c in codes]
    append_audit(db, user.org_id, user.id, user.email, "auth.mfa_enabled", "user", user.id)
    db.commit()
    return {"enabled": True, "recovery_codes": codes,
            "warning": "store these recovery codes now; each works once and only hashes are retained"}


class MfaDisableIn(BaseModel):
    code: str | None = None
    password: str | None = None


@app.post("/api/v1/auth/mfa/disable")
def mfa_disable(body: MfaDisableIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    authorized = False
    if user.totp_enabled and user.totp_secret_enc and body.code and \
            totp_verify(decrypt_secret(user.totp_secret_enc), body.code):
        authorized = True
    if body.password and verify_password(body.password, user.password_hash):
        authorized = True
    if not authorized:
        raise HTTPException(403, "provide a valid authenticator code or your password")
    user.totp_enabled = False
    user.totp_secret_enc = None
    user.recovery_code_hashes = []
    append_audit(db, user.org_id, user.id, user.email, "auth.mfa_disabled", "user", user.id)
    db.commit()
    return {"enabled": False}


# ---------- SSO (OIDC authorization-code flow) ----------
def _sso_cfg() -> dict:
    return {
        "enabled": bool(os.environ.get("SSO_ISSUER_URL") and os.environ.get("SSO_CLIENT_ID")),
        "issuer": (os.environ.get("SSO_ISSUER_URL") or "").rstrip("/"),
        "client_id": os.environ.get("SSO_CLIENT_ID", ""),
        "client_secret": os.environ.get("SSO_CLIENT_SECRET", ""),
        "provider_name": os.environ.get("SSO_PROVIDER_NAME", "SSO"),
        "default_org_id": os.environ.get("SSO_DEFAULT_ORG_ID", ""),
        "default_role": os.environ.get("SSO_DEFAULT_ROLE", "read_only"),
    }


_oidc_cache: dict = {"expires": 0.0, "data": None}


def _oidc_discovery() -> dict:
    cfg = _sso_cfg()
    if not cfg["enabled"]:
        raise HTTPException(503, "SSO is not configured (set SSO_ISSUER_URL and SSO_CLIENT_ID)")
    now = time.time()
    if _oidc_cache["data"] and _oidc_cache["expires"] > now:
        return _oidc_cache["data"]
    import httpx
    try:
        r = httpx.get(f"{cfg['issuer']}/.well-known/openid-configuration", timeout=10)
        r.raise_for_status()
        data = r.json()
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(502, f"SSO discovery failed: {e}")
    _oidc_cache.update(data=data, expires=now + 300)
    return data


@app.get("/api/v1/auth/sso/config")
def sso_config():
    cfg = _sso_cfg()
    return {"enabled": cfg["enabled"], "provider_name": cfg["provider_name"]}


@app.get("/api/v1/auth/sso/login")
def sso_login(request: Request):
    cfg = _sso_cfg()
    disc = _oidc_discovery()
    nonce = secrets.token_urlsafe(16)
    state = sign_data({"purpose": "sso", "nonce": nonce, "exp": int(time.time()) + 600})
    redirect_uri = os.environ.get("SSO_REDIRECT_URI") or str(request.url_for("sso_callback"))
    from urllib.parse import urlencode
    params = {
        "client_id": cfg["client_id"], "redirect_uri": redirect_uri,
        "response_type": "code", "scope": os.environ.get("SSO_SCOPES", "openid email profile"),
        "state": state, "nonce": nonce,
    }
    resp = RedirectResponse(f"{disc['authorization_endpoint']}?{urlencode(params)}", status_code=302)
    secure = os.environ.get("ENVIRONMENT", "development") == "production"
    resp.set_cookie("match_sso_state", state, httponly=True, samesite="lax",
                    path="/api/v1/auth/sso", max_age=600, secure=secure)
    return resp


@app.get("/api/v1/auth/sso/callback", name="sso_callback")
def sso_callback(request: Request, code: str | None = None, state: str | None = None,
                 error: str | None = None, db: Session = Depends(get_db)):
    if error:
        raise HTTPException(401, f"SSO provider error: {error}")
    if not code or not state:
        raise HTTPException(401, "missing code/state")
    cookie_state = request.cookies.get("match_sso_state", "")
    payload = verify_data(state)
    if not payload or payload.get("purpose") != "sso" or not cookie_state or \
            not hmac.compare_digest(cookie_state, state):
        raise HTTPException(401, "invalid SSO state")
    cfg = _sso_cfg()
    disc = _oidc_discovery()
    import httpx
    redirect_uri = os.environ.get("SSO_REDIRECT_URI") or str(request.url_for("sso_callback"))
    try:
        tok_resp = httpx.post(disc["token_endpoint"], timeout=15,
                              data={"grant_type": "authorization_code", "code": code,
                                    "redirect_uri": redirect_uri, "client_id": cfg["client_id"]},
                              auth=(cfg["client_id"], cfg["client_secret"]))
        tok_resp.raise_for_status()
        id_token = tok_resp.json()["id_token"]
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(502, f"SSO token exchange failed: {e}")
    try:
        import jwt as _jwt
        signing_key = _jwt.PyJWKClient(disc["jwks_uri"]).get_signing_key_from_jwt(id_token)
        claims = _jwt.decode(id_token, signing_key.key, algorithms=["RS256"],
                             audience=cfg["client_id"], issuer=cfg["issuer"],
                             options={"require": ["exp", "iat", "aud", "iss"]})
    except Exception as e:
        raise HTTPException(401, f"invalid id_token: {e}")
    if claims.get("nonce") != payload.get("nonce"):
        raise HTTPException(401, "SSO nonce mismatch")
    email = str(claims.get("email") or "").lower()
    subject = str(claims.get("sub") or "")
    if not email or not subject:
        raise HTTPException(401, "id_token missing email/subject")
    # Org resolution: tid/org_id claim -> SSO_DEFAULT_ORG_ID -> SSO_ORG_DOMAIN_MAP (JSON domain->org_id)
    org_id = None
    for claim in ("tid", "org_id"):
        cand = str(claims.get(claim) or "")
        if cand and db.get(Organization, cand):
            org_id = cand; break
    if not org_id and cfg["default_org_id"] and db.get(Organization, cfg["default_org_id"]):
        org_id = cfg["default_org_id"]
    if not org_id:
        try:
            mapping = json.loads(os.environ.get("SSO_ORG_DOMAIN_MAP", "{}"))
        except Exception:
            mapping = {}
        domain = email.rsplit("@", 1)[-1]
        cand = str(mapping.get(domain) or "")
        if cand and db.get(Organization, cand):
            org_id = cand
    if not org_id:
        raise HTTPException(500, "SSO org mapping not configured (set SSO_DEFAULT_ORG_ID or SSO_ORG_DOMAIN_MAP)")
    user = db.execute(select(User).where(User.auth_provider == "sso",
                                         User.sso_subject == subject)).scalar_one_or_none()
    provisioned = False
    if user is None:
        user = db.execute(select(User).where(User.org_id == org_id, User.email == email)).scalar_one_or_none()
        if user is not None:  # link verified IdP identity to existing account
            user.auth_provider = "sso"; user.sso_subject = subject
        else:
            role = cfg["default_role"] if cfg["default_role"] in ROLES else "read_only"
            user = User(org_id=org_id, email=email, password_hash=hash_password(secrets.token_urlsafe(32)),
                        role=role, auth_provider="sso", sso_subject=subject)
            db.add(user); provisioned = True
            db.flush()  # apply column defaults (is_active) before the check below
    if not user.is_active:
        raise HTTPException(401, "user inactive")
    append_audit(db, org_id, user.id, user.email,
                 "auth.sso_provisioned" if provisioned else "auth.sso_login", "user", user.id,
                 payload={"subject": subject})
    db.commit()
    if getattr(user, "totp_enabled", False):
        return RedirectResponse(f"/#mfa={make_mfa_token(user.id)}", status_code=302)
    token, _enroll = _issue_token(db, user)
    resp = RedirectResponse("/", status_code=302)
    _set_auth_cookies(resp, token)
    resp.delete_cookie("match_sso_state", path="/api/v1/auth/sso")
    return resp


@app.get("/api/v1/auth/me")
def me(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    org = db.get(Organization, user.org_id)
    return {"id": user.id, "email": user.email, "role": user.role, "org_id": user.org_id,
            "org_name": org.name if org else None,
            "is_demo": bool(org and "SYNTHETIC DEMO" in (org.name or "")),
            "auth_provider": getattr(user, "auth_provider", "local"),
            "mfa_enabled": bool(getattr(user, "totp_enabled", False)),
            "mfa_enrollment_required": bool(org is not None and getattr(org, "require_mfa", False)
                                            and not getattr(user, "totp_enabled", False))}


@app.get("/api/v1/organization")
def get_organization(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    org = db.get(Organization, user.org_id)
    return {"id": org.id, "name": org.name, "require_mfa": bool(org.require_mfa),
            "require_separation_of_duties": org.require_separation_of_duties,
            "require_import_approval": org.require_import_approval}


class OrgPatchIn(BaseModel):
    require_mfa: bool | None = None
    require_separation_of_duties: bool | None = None
    require_import_approval: bool | None = None


@app.patch("/api/v1/organization")
def patch_organization(body: OrgPatchIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    require_role(user, ADMIN_ROLES)
    org = db.get(Organization, user.org_id)
    changes = {}
    for field in ("require_mfa", "require_separation_of_duties", "require_import_approval"):
        val = getattr(body, field)
        if val is not None:
            setattr(org, field, val)
            changes[field] = val
    append_audit(db, org.id, user.id, user.email, "org.settings_changed", "organization", org.id,
                 payload={"changes": changes})
    db.commit()
    return {"id": org.id, "require_mfa": bool(org.require_mfa),
            "require_separation_of_duties": org.require_separation_of_duties,
            "require_import_approval": org.require_import_approval}


class PasswordResetRequestIn(BaseModel):
    email: str


class PasswordResetConfirmIn(BaseModel):
    token: str
    new_password: str = Field(min_length=10, max_length=200)


def _send_reset_email(email: str, token: str) -> None:
    """Send the password-reset link over SMTP (STARTTLS by default, SSL optional).

    Required env: SMTP_HOST. Optional: SMTP_PORT (587), SMTP_SECURITY
    (starttls|ssl|none), SMTP_USER, SMTP_PASSWORD, SMTP_FROM, APP_BASE_URL.
    Raises on delivery failure so callers can log it (never exposes details to
    the requesting user, preventing account enumeration).
    """
    import smtplib
    import ssl as _ssl
    from email.message import EmailMessage
    host = os.environ.get("SMTP_HOST", "").strip()
    if not host:
        raise RuntimeError("email delivery is not configured (SMTP_HOST missing)")
    port = int(os.environ.get("SMTP_PORT", "587"))
    security = os.environ.get("SMTP_SECURITY", "starttls").strip().lower()
    smtp_user = os.environ.get("SMTP_USER", "").strip()
    smtp_password = os.environ.get("SMTP_PASSWORD", "")
    base = os.environ.get("APP_BASE_URL", "http://127.0.0.1:5174").rstrip("/")
    link = f"{base}/?reset_token={token}"
    msg = EmailMessage()
    msg["Subject"] = "Match password reset"
    msg["From"] = os.environ.get("SMTP_FROM", smtp_user or "match@localhost")
    msg["To"] = email
    msg.set_content(
        "A password reset was requested for your Match account.\n\n"
        f"Open this link (valid for 1 hour):\n{link}\n\n"
        f"If the link does not open, paste this token on the reset screen: {token}\n\n"
        "If you did not request this, you can ignore this email — your password stays unchanged.\n")
    ctx = _ssl.create_default_context()
    if security == "ssl":
        client = smtplib.SMTP_SSL(host, port, timeout=20, context=ctx)
    else:
        client = smtplib.SMTP(host, port, timeout=20)
    try:
        if security == "starttls":
            client.ehlo()
            client.starttls(context=ctx)
            client.ehlo()
        if smtp_user:
            client.login(smtp_user, smtp_password)
        client.send_message(msg)
    finally:
        try:
            client.quit()
        except Exception:
            pass


@app.post("/api/v1/auth/password-reset/request")
def password_reset_request(body: PasswordResetRequestIn, db: Session = Depends(get_db)):
    user = db.execute(select(User).where(User.email == body.email.lower())).scalar_one_or_none()
    out = {"ok": True}
    if user and user.is_active:
        token = secrets.token_urlsafe(32)
        db.add(PasswordResetToken(user_id=user.id,
                                  token_hash=hashlib.sha256(token.encode()).hexdigest(),
                                  expires_at=datetime.now(timezone.utc) + timedelta(hours=1)))
        append_audit(db, user.org_id, user.id, user.email, "auth.password_reset_requested", "user", user.id)
        db.commit()
        try:
            _send_reset_email(user.email, token)
        except Exception as e:
            logger.warning("password reset email failed: %s", e)
        if os.environ.get("ENVIRONMENT", "development") != "production":
            out["reset_token"] = token  # dev/local convenience; production delivers via email only
    return out


@app.post("/api/v1/auth/password-reset/confirm")
def password_reset_confirm(body: PasswordResetConfirmIn, db: Session = Depends(get_db)):
    rec = db.execute(select(PasswordResetToken).where(
        PasswordResetToken.token_hash == hashlib.sha256(body.token.encode()).hexdigest())).scalar_one_or_none()
    if not rec:
        raise HTTPException(401, "invalid or expired reset token")
    expires = rec.expires_at
    if expires is not None and expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)  # SQLite drivers return naive datetimes
    if rec.used_at is not None or expires < datetime.now(timezone.utc):
        raise HTTPException(401, "invalid or expired reset token")
    user = db.get(User, rec.user_id)
    if not user or not user.is_active:
        raise HTTPException(401, "invalid or expired reset token")
    user.password_hash = hash_password(body.new_password)
    user.token_version = int(user.token_version or 1) + 1  # revoke all sessions
    rec.used_at = datetime.now(timezone.utc)
    append_audit(db, user.org_id, user.id, user.email, "auth.password_reset_completed", "user", user.id)
    db.commit()
    return {"ok": True}


class UserIn(BaseModel):
    email: str
    password: str = Field(min_length=10)
    role: str


class UserUpdateIn(BaseModel):
    email: str | None = None
    role: str | None = None
    is_active: bool | None = None
    password: str | None = Field(default=None, min_length=10, max_length=200)


def _active_owner_count(db: Session, org_id: str) -> int:
    return int(db.execute(select(func.count()).select_from(User).where(
        User.org_id == org_id, User.role == "owner", User.is_active.is_(True))).scalar() or 0)


@app.post("/api/v1/users", status_code=201)
def create_user(body: UserIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    require_role(user, ADMIN_ROLES)
    if body.role not in ROLES:
        raise HTTPException(422, f"invalid role {body.role}")
    email = body.email.strip().lower()
    if "@" not in email:
        raise HTTPException(422, "invalid email")
    if db.execute(select(User).where(User.org_id == user.org_id, User.email == email)).scalar_one_or_none():
        raise HTTPException(409, "user exists in org")
    u = User(org_id=user.org_id, email=email, password_hash=hash_password(body.password), role=body.role)
    db.add(u); db.flush()
    append_audit(db, user.org_id, user.id, user.email, "user.created", "user", u.id, payload={"role": body.role})
    db.commit()
    return {"id": u.id, "email": u.email, "role": u.role, "is_active": u.is_active}


@app.patch("/api/v1/users/{user_id}")
def update_user(user_id: str, body: UserUpdateIn, db: Session = Depends(get_db),
                user: User = Depends(get_current_user)):
    """Update a team member's email, role, active flag or password.

    Guardrails: cannot deactivate yourself; the last active owner can never be
    demoted or deactivated; changing password/deactivating revokes all sessions
    (token_version bump)."""
    require_role(user, ADMIN_ROLES)
    target = scoped(db, User, user.org_id, user_id)
    fields = body.model_fields_set
    changes: dict = {}
    new_role = target.role
    new_active = bool(target.is_active)
    if "email" in fields:
        email = (body.email or "").strip().lower()
        if "@" not in email or len(email) > 320:
            raise HTTPException(422, "invalid email")
        if email != target.email:
            clash = db.execute(select(User).where(User.org_id == user.org_id, User.email == email,
                                                  User.id != target.id)).scalar_one_or_none()
            if clash:
                raise HTTPException(409, "email already used by another user in this organization")
            changes["email"] = {"from": target.email, "to": email}
            target.email = email
    if "role" in fields:
        role = (body.role or "").strip()
        if role not in ROLES:
            raise HTTPException(422, f"invalid role {role!r}; supported: {sorted(ROLES)}")
        new_role = role
        if role != target.role:
            changes["role"] = {"from": target.role, "to": role}
    if "is_active" in fields and body.is_active is not None:
        new_active = bool(body.is_active)
        if new_active != bool(target.is_active):
            changes["is_active"] = {"from": bool(target.is_active), "to": new_active}
    if target.id == user.id and not new_active:
        raise HTTPException(422, "you cannot deactivate your own account")
    if target.role == "owner" and target.is_active and (new_role != "owner" or not new_active) \
            and _active_owner_count(db, user.org_id) <= 1:
        raise HTTPException(422, "cannot remove or demote the last active owner")
    if new_role != target.role:
        target.role = new_role
    if new_active != bool(target.is_active):
        target.is_active = new_active
        target.token_version = int(target.token_version or 1) + 1  # revoke sessions immediately
    if "password" in fields and body.password is not None:
        target.password_hash = hash_password(body.password)
        target.token_version = int(target.token_version or 1) + 1
        changes["password"] = "reset"
    if changes:
        append_audit(db, user.org_id, user.id, user.email, "user.updated", "user", target.id,
                     payload={"changes": changes})
        db.commit()
        db.refresh(target)
    return {"id": target.id, "email": target.email, "role": target.role, "is_active": target.is_active}


@app.delete("/api/v1/users/{user_id}")
def delete_user(user_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Soft-delete (deactivate) a team member. Audit/foreign-key evidence is
    preserved; all sessions are revoked immediately. Last active owner and
    self-deletion are refused."""
    require_role(user, ADMIN_ROLES)
    target = scoped(db, User, user.org_id, user_id)
    if target.id == user.id:
        raise HTTPException(422, "you cannot delete your own account")
    if target.role == "owner" and target.is_active and _active_owner_count(db, user.org_id) <= 1:
        raise HTTPException(422, "cannot delete the last active owner")
    if target.is_active:
        target.is_active = False
        target.token_version = int(target.token_version or 1) + 1
        append_audit(db, user.org_id, user.id, user.email, "user.deleted", "user", target.id,
                     payload={"email": target.email, "role": target.role, "soft_deleted": True})
        db.commit()
    return {"deleted": True, "deactivated": True, "id": target.id}


@app.get("/api/v1/users")
def list_users(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    require_role(user, ADMIN_ROLES | {"auditor"})
    rows = db.execute(select(User).where(User.org_id == user.org_id).order_by(User.created_at)).scalars().all()
    return [{"id": u.id, "email": u.email, "role": u.role, "is_active": u.is_active} for u in rows]


@app.post("/api/v1/api-keys", status_code=201)
def create_api_key(body: dict, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    require_role(user, ADMIN_ROLES)
    key = new_api_key()
    rec = ApiKey(org_id=user.org_id, user_id=user.id, key_hash=hash_api_key(key), label=str(body.get("label", ""))[:120])
    db.add(rec); db.flush()
    append_audit(db, user.org_id, user.id, user.email, "apikey.created", "api_key", rec.id)
    db.commit()
    return {"id": rec.id, "api_key": key, "warning": "store this key now; only its hash is retained"}


# ---------- accounts / sources / profiles ----------
ACCOUNT_TYPES = {"bank", "payment_provider", "internal", "erp"}


def _account_out(a: FinancialAccount) -> dict:
    return {"id": a.id, "name": a.name, "account_type": a.account_type, "currency": a.currency}


def _clean_account_name(raw: str | None) -> str:
    name = (raw or "").strip()
    if not name:
        raise HTTPException(422, "account name cannot be empty")
    if len(name) > 200:
        raise HTTPException(422, "account name must be at most 200 characters")
    return name


def _clean_profile_name(raw: str | None) -> str:
    name = (raw or "").strip()
    if not name:
        raise HTTPException(422, "profile name cannot be empty")
    if len(name) > 200:
        raise HTTPException(422, "profile name must be at most 200 characters")
    return name


def _clean_account_type(raw: str | None) -> str:
    at = (raw or "").strip().lower()
    if at not in ACCOUNT_TYPES:
        raise HTTPException(422, f"unsupported account_type {raw!r}; supported: {sorted(ACCOUNT_TYPES)}")
    return at


def _clean_account_currency(db: Session, raw: str | None) -> str | None:
    code = (raw or "").strip().upper()
    if not code:
        return None
    if not re.match(r"^[A-Z]{3}$", code):
        raise HTTPException(422, f"invalid currency code {raw!r}")
    if db.get(Currency, code) is None:
        raise HTTPException(422, f"unknown currency code (no metadata): {code!r}")
    return code


class AccountIn(BaseModel):
    name: str
    account_type: str = "bank"
    currency: str | None = None


class AccountUpdateIn(BaseModel):
    name: str | None = None
    account_type: str | None = None
    currency: str | None = None


@app.post("/api/v1/accounts", status_code=201)
def create_account(body: AccountIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    require_role(user, WRITE_ROLES)
    name = _clean_account_name(body.name)
    account_type = _clean_account_type(body.account_type)
    currency = _clean_account_currency(db, body.currency)
    a = FinancialAccount(org_id=user.org_id, name=name, account_type=account_type, currency=currency)
    db.add(a); db.flush()
    append_audit(db, user.org_id, user.id, user.email, "account.created", "financial_account", a.id)
    db.commit()
    return _account_out(a)


@app.get("/api/v1/accounts")
def list_accounts(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    rows = db.execute(select(FinancialAccount)
                      .where(FinancialAccount.org_id == user.org_id,
                             FinancialAccount.deleted_at.is_(None))
                      .order_by(FinancialAccount.created_at)).scalars().all()
    return [_account_out(a) for a in rows]


@app.patch("/api/v1/accounts/{account_id}")
def update_account(account_id: str, body: AccountUpdateIn, db: Session = Depends(get_db),
                   user: User = Depends(get_current_user)):
    require_role(user, WRITE_ROLES)
    a = scoped_active(db, FinancialAccount, user.org_id, account_id)
    fields = body.model_fields_set
    changes: dict[str, dict] = {}
    if "name" in fields:
        name = _clean_account_name(body.name)
        if name != a.name:
            changes["name"] = {"from": a.name, "to": name}
            a.name = name
    if "account_type" in fields:
        account_type = _clean_account_type(body.account_type)
        if account_type != a.account_type:
            changes["account_type"] = {"from": a.account_type, "to": account_type}
            a.account_type = account_type
    if "currency" in fields:
        currency = _clean_account_currency(db, body.currency)
        if currency != a.currency:
            changes["currency"] = {"from": a.currency, "to": currency}
            a.currency = currency
    if changes:
        append_audit(db, user.org_id, user.id, user.email, "account.updated", "financial_account", a.id,
                     payload={"changes": changes})
        db.commit()
        db.refresh(a)
    return _account_out(a)


@app.delete("/api/v1/accounts/{account_id}")
def delete_account(account_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Delete an account. Unused accounts (no import batches/transactions) are
    hard-deleted together with their profiles and data sources. Accounts that
    have imported data are soft-deleted: they and their profiles disappear from
    active lists and cannot be used for new imports, while batches,
    transactions and the audit trail are preserved."""
    require_role(user, WRITE_ROLES)
    a = scoped_active(db, FinancialAccount, user.org_id, account_id)
    profiles = db.execute(
        select(ImportProfile).where(ImportProfile.org_id == user.org_id,
                                    ImportProfile.account_id == a.id)).scalars().all()
    profile_ids = [p.id for p in profiles]
    src_ids = [s.id for s in db.execute(
        select(DataSource).where(DataSource.org_id == user.org_id,
                                 DataSource.account_id == a.id)).scalars().all()]
    batch_q = select(func.count()).select_from(ImportBatch).where(
        ImportBatch.org_id == user.org_id)
    if profile_ids:
        batch_q = batch_q.where(or_(ImportBatch.account_id == a.id,
                                    ImportBatch.profile_id.in_(profile_ids)))
    else:
        batch_q = batch_q.where(ImportBatch.account_id == a.id)
    batch_count = int(db.execute(batch_q).scalar() or 0)
    txn_count = int(db.execute(select(func.count()).select_from(NormalizedTransaction).where(
        NormalizedTransaction.org_id == user.org_id,
        NormalizedTransaction.account_id == a.id)).scalar() or 0)
    snapshot = _account_out(a)
    if src_ids:
        db.execute(sa_delete(DataSource).where(DataSource.org_id == user.org_id,
                                               DataSource.id.in_(src_ids)))
    if batch_count or txn_count:
        now_utc = datetime.now(timezone.utc)
        a.deleted_at = now_utc
        hidden_profiles = 0
        for p in profiles:
            if p.deleted_at is None:
                p.deleted_at = now_utc
                hidden_profiles += 1
        append_audit(db, user.org_id, user.id, user.email, "account.deleted", "financial_account", account_id,
                     payload={"account": snapshot, "soft_deleted": True,
                              "referenced_batches": batch_count, "referenced_transactions": txn_count,
                              "deleted_profiles": hidden_profiles, "deleted_sources": len(src_ids)})
        db.commit()
        return {"deleted": True, "id": account_id, "soft_deleted": True,
                "deleted_profiles": hidden_profiles, "referenced_batches": batch_count}
    if profile_ids:
        db.execute(sa_delete(ImportProfile).where(ImportProfile.org_id == user.org_id,
                                                  ImportProfile.id.in_(profile_ids)))
    db.delete(a)
    append_audit(db, user.org_id, user.id, user.email, "account.deleted", "financial_account", account_id,
                 payload={"account": snapshot, "soft_deleted": False,
                          "deleted_profiles": len(profile_ids), "deleted_sources": len(src_ids)})
    db.commit()
    return {"deleted": True, "id": account_id, "soft_deleted": False,
            "deleted_profiles": len(profile_ids), "referenced_batches": 0}


class SourceIn(BaseModel):
    account_id: str
    name: str
    kind: str = "file_import"


@app.post("/api/v1/data-sources", status_code=201)
def create_source(body: SourceIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    require_role(user, WRITE_ROLES)
    scoped_active(db, FinancialAccount, user.org_id, body.account_id)
    s = DataSource(org_id=user.org_id, account_id=body.account_id, name=body.name, kind=body.kind)
    db.add(s); db.flush(); db.commit()
    return {"id": s.id, "name": s.name, "account_id": s.account_id, "kind": s.kind}


@app.get("/api/v1/data-sources")
def list_sources(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    rows = db.execute(select(DataSource).where(DataSource.org_id == user.org_id)).scalars().all()
    return [{"id": s.id, "name": s.name, "account_id": s.account_id, "kind": s.kind} for s in rows]


def _profile_out(p: ImportProfile) -> dict:
    return {"id": p.id, "name": p.name, "version": p.version, "account_id": p.account_id, "config": p.config}


def _prepare_profile_config(cfg: dict) -> dict:
    cfg = dict(cfg or {})
    mapping = cfg.get("column_mapping") or {}
    if not isinstance(mapping, dict):
        raise HTTPException(422, "column_mapping must be an object")
    cfg["column_mapping"] = mapping
    from .financial import CURRENCY_RE as _CURRENCY_RE
    default_currency = str(cfg.get("default_currency") or "").strip().upper()
    if default_currency and not _CURRENCY_RE.match(default_currency):
        raise HTTPException(422, f"invalid default_currency {default_currency!r}")
    if default_currency:
        cfg["default_currency"] = default_currency
    required_logical = ["external_reference", "amount", "transaction_date"]
    if not default_currency:
        required_logical.append("currency")
    for logical in required_logical:
        if not mapping.get(logical):
            raise HTTPException(422, f"column_mapping missing {logical}"
                                       + ("" if logical != "currency" else " (or set default_currency)"))
    if default_currency and not mapping.get("currency"):
        cfg["required_columns"] = ["external_reference", "amount", "transaction_date"]
    from .importer import SUPPORTED_SIGN_CONVENTIONS as _SSC
    convention = str(cfg.get("sign_convention") or "SIGNED_AS_PROVIDED").upper()
    if convention not in _SSC:
        raise HTTPException(422, f"unsupported sign_convention {convention!r}; supported: {sorted(_SSC)}")
    cfg["sign_convention"] = convention
    if convention == "ABSOLUTE_WITH_DIRECTION" and not cfg.get("direction_field") and "direction" not in mapping:
        raise HTTPException(422, "ABSOLUTE_WITH_DIRECTION requires direction_field (or a 'direction' column_mapping)")
    if convention == "SOURCE_SPECIFIC_MAPPING":
        m = cfg.get("source_sign_mapping") or {}
        if not isinstance(m, dict) or not m or any(v not in (1, -1, "1", "-1", "+1") for v in m.values()):
            raise HTTPException(422, "SOURCE_SPECIFIC_MAPPING requires source_sign_mapping {type: ±1}")
    return cfg


class ProfileIn(BaseModel):
    account_id: str
    name: str
    version: int = 1
    config: dict


class ProfileUpdateIn(BaseModel):
    account_id: str | None = None
    name: str | None = None
    version: int | None = None
    config: dict | None = None


@app.post("/api/v1/import-profiles", status_code=201)
def create_profile(body: ProfileIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    require_role(user, WRITE_ROLES)
    scoped_active(db, FinancialAccount, user.org_id, body.account_id)
    name = _clean_profile_name(body.name)
    cfg = _prepare_profile_config(body.config or {})
    p = ImportProfile(org_id=user.org_id, account_id=body.account_id, name=name,
                      version=body.version, config=cfg, created_by=user.id)
    db.add(p)
    try:
        db.flush()
    except Exception:
        db.rollback(); raise HTTPException(409, "profile name+version already exists")
    append_audit(db, user.org_id, user.id, user.email, "import_profile.created", "import_profile", p.id,
                 payload={"name": name, "version": body.version})
    db.commit()
    return _profile_out(p)


@app.patch("/api/v1/import-profiles/{profile_id}")
def update_profile(profile_id: str, body: ProfileUpdateIn, db: Session = Depends(get_db),
                   user: User = Depends(get_current_user)):
    require_role(user, WRITE_ROLES)
    p = scoped_active(db, ImportProfile, user.org_id, profile_id)
    fields = body.model_fields_set
    changes: dict[str, dict] = {}
    if "account_id" in fields:
        if not body.account_id:
            raise HTTPException(422, "account_id cannot be empty")
        scoped_active(db, FinancialAccount, user.org_id, body.account_id)
        if body.account_id != p.account_id:
            changes["account_id"] = {"from": p.account_id, "to": body.account_id}
            p.account_id = body.account_id
    if "name" in fields:
        name = _clean_profile_name(body.name)
        if name != p.name:
            changes["name"] = {"from": p.name, "to": name}
            p.name = name
    if "version" in fields:
        if body.version is None or body.version < 1:
            raise HTTPException(422, "version must be >= 1")
        if body.version != p.version:
            changes["version"] = {"from": p.version, "to": body.version}
            p.version = body.version
    if "config" in fields:
        if body.config is None:
            raise HTTPException(422, "config cannot be null")
        cfg = _prepare_profile_config(body.config)
        if cfg != (p.config or {}):
            changes["config"] = {"from": p.config or {}, "to": cfg}
            p.config = cfg
    if changes:
        try:
            db.flush()
        except Exception:
            db.rollback(); raise HTTPException(409, "profile name+version already exists")
        append_audit(db, user.org_id, user.id, user.email, "import_profile.updated", "import_profile", p.id,
                     payload={"changes": changes})
        db.commit()
        db.refresh(p)
    return _profile_out(p)


@app.delete("/api/v1/import-profiles/{profile_id}")
def delete_profile(profile_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Delete an import profile. Profiles referenced by existing batches are
    soft-deleted (hidden from active lists, new imports rejected); unused
    profiles are hard-deleted."""
    require_role(user, WRITE_ROLES)
    p = scoped_active(db, ImportProfile, user.org_id, profile_id)
    batch_count = int(db.execute(select(func.count()).select_from(ImportBatch).where(
        ImportBatch.org_id == user.org_id, ImportBatch.profile_id == p.id)).scalar() or 0)
    snapshot = _profile_out(p)
    if batch_count:
        p.deleted_at = datetime.now(timezone.utc)
        append_audit(db, user.org_id, user.id, user.email, "import_profile.deleted", "import_profile", p.id,
                     payload={"profile": snapshot, "soft_deleted": True, "referenced_batches": batch_count})
        db.commit()
        return {"deleted": True, "id": p.id, "soft_deleted": True, "referenced_batches": batch_count}
    append_audit(db, user.org_id, user.id, user.email, "import_profile.deleted", "import_profile", p.id,
                 payload={"profile": snapshot, "soft_deleted": False, "referenced_batches": 0})
    db.delete(p)
    db.commit()
    return {"deleted": True, "id": profile_id, "soft_deleted": False, "referenced_batches": 0}


@app.get("/api/v1/import-profiles")
def list_profiles(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    rows = db.execute(select(ImportProfile)
                      .where(ImportProfile.org_id == user.org_id,
                             ImportProfile.deleted_at.is_(None))
                      .order_by(ImportProfile.created_at)).scalars().all()
    return [_profile_out(p) for p in rows]


# ---------- imports ----------
@app.post("/api/v1/imports", status_code=201)
async def create_import(profile_id: str = Form(...), account_id: str = Form(...),
                        file: UploadFile = File(...),
                        db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    require_role(user, WRITE_ROLES)
    profile = scoped_active(db, ImportProfile, user.org_id, profile_id)
    scoped_active(db, FinancialAccount, user.org_id, account_id)
    data = await file.read()
    pcfg = profile.config or {}
    encoding = pcfg.get("encoding") or "utf-8"
    delimiter = pcfg.get("csv_delimiter") or ","
    try:
        file_type = sniff_and_validate_file(file.filename or "", data, encoding=encoding)
    except ImportFailure as e:
        raise HTTPException(422, str(e))
    checksum = hashlib.sha256(data).hexdigest()
    dup = db.execute(select(ImportBatch).where(ImportBatch.org_id == user.org_id,
                                               ImportBatch.checksum == checksum)).scalar_one_or_none()
    if dup:
        raise HTTPException(409, f"duplicate upload: same checksum as batch {dup.id} (status {dup.status})")
    try:
        rows = extract_rows(file_type, data, delimiter=delimiter, encoding=encoding)
    except ImportFailure as e:
        raise HTTPException(422, str(e))
    batch = ImportBatch(org_id=user.org_id, profile_id=profile.id, account_id=account_id,
                        uploaded_by=user.id, original_filename=Path_name(file.filename),
                        stored_path="", checksum=checksum, file_type=file_type, status="STAGED",
                        total_rows=len(rows))
    db.add(batch); db.flush()
    path = store_original(user.org_id, batch.id, file.filename or "upload", data, batch=batch)
    batch.stored_path = str(path)
    valid = invalid = dups = 0
    totals: dict[str, Decimal] = {}
    # existing committed keys for duplicate-candidate detection
    existing_keys = set()
    for t in db.execute(select(NormalizedTransaction).where(NormalizedTransaction.org_id == user.org_id)).scalars().all():
        existing_keys.add((t.external_reference, str(t.signed_amount), t.currency, t.transaction_at.date().isoformat()))
    seen_in_file = set()
    from .financial import load_currency_scales
    scales = load_currency_scales(db)  # DB-authoritative currency scales for this import
    for row in rows:
        norm, errors = validate_and_normalize_preview(row, profile.config, scales=scales)
        is_dup = False
        if norm:
            key = (norm["external_reference"], str(norm["signed_amount"]), norm["currency"],
                   norm["transaction_at"].date().isoformat())
            if key in existing_keys or key in seen_in_file:
                is_dup = True; dups += 1
            seen_in_file.add(key)
        else:
            invalid += 1
        if not errors:
            valid += 1
        raw_evidence = {k: v for k, v in row.items() if k != "_row_number"}
        db.add(SourceRecord(org_id=user.org_id, batch_id=batch.id, row_number=int(row.get("_row_number", 0)),
                            raw=raw_evidence, validation_errors=errors,
                            is_valid=not errors, duplicate_candidate=is_dup))
        if norm:
            totals[norm["currency"]] = totals.get(norm["currency"], Decimal(0)) + norm["signed_amount"]
    batch.valid_rows = valid; batch.invalid_rows = len(rows) - valid if errors else sum(
        1 for _ in [0]) * 0 + (len(rows) - valid)
    batch.duplicate_rows = dups
    batch.control_total_by_currency = {k: str(v) for k, v in totals.items()}
    append_audit(db, user.org_id, user.id, user.email, "import.staged", "import_batch", batch.id,
                 payload={"rows": len(rows), "valid": valid, "invalid": batch.invalid_rows,
                          "duplicates": dups, "checksum": checksum})
    db.commit()
    return {"id": batch.id, "status": batch.status, "total_rows": batch.total_rows,
            "valid_rows": batch.valid_rows, "invalid_rows": batch.invalid_rows,
            "duplicate_rows": batch.duplicate_rows, "checksum": checksum,
            "control_total_by_currency": batch.control_total_by_currency,
            "file_type": file_type}


def Path_name(n):
    from pathlib import Path
    return Path(n or "upload").name[:500]


@app.get("/api/v1/imports")
def list_imports(db: Session = Depends(get_db), user: User = Depends(get_current_user),
                 page: int = Query(1, ge=1), size: int = Query(50, ge=1, le=200)):
    q = select(ImportBatch).where(ImportBatch.org_id == user.org_id).order_by(ImportBatch.created_at.desc())
    total = db.execute(select(func.count()).select_from(ImportBatch).where(ImportBatch.org_id == user.org_id)).scalar()
    rows = db.execute(q.offset((page - 1) * size).limit(size)).scalars().all()
    return {"items": [{"id": b.id, "status": b.status, "original_filename": b.original_filename,
                       "file_type": b.file_type, "total_rows": b.total_rows, "valid_rows": b.valid_rows,
                       "invalid_rows": b.invalid_rows, "duplicate_rows": b.duplicate_rows,
                       "control_total_by_currency": b.control_total_by_currency,
                       "created_at": b.created_at.isoformat() if b.created_at else None} for b in rows],
            "total": total, "page": page, "size": size}


@app.get("/api/v1/imports/{batch_id}")
def get_import(batch_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    b = scoped(db, ImportBatch, user.org_id, batch_id)
    return {"id": b.id, "status": b.status, "total_rows": b.total_rows, "valid_rows": b.valid_rows,
            "invalid_rows": b.invalid_rows, "duplicate_rows": b.duplicate_rows,
            "control_total_by_currency": b.control_total_by_currency, "checksum": b.checksum,
            "uploaded_by": b.uploaded_by, "committed_by": b.committed_by}


@app.get("/api/v1/imports/{batch_id}/rows")
def import_rows(batch_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user),
                page: int = Query(1, ge=1), size: int = Query(100, ge=1, le=500),
                only_invalid: bool = False):
    scoped(db, ImportBatch, user.org_id, batch_id)
    q = select(SourceRecord).where(SourceRecord.batch_id == batch_id)
    if only_invalid:
        q = q.where(SourceRecord.is_valid.is_(False))
    q = q.order_by(SourceRecord.row_number)
    total = db.execute(select(func.count()).select_from(SourceRecord).where(SourceRecord.batch_id == batch_id)
                       .where(SourceRecord.is_valid.is_(False)) if only_invalid else
                       select(func.count()).select_from(SourceRecord).where(SourceRecord.batch_id == batch_id)).scalar()
    rows = db.execute(q.offset((page - 1) * size).limit(size)).scalars().all()
    return {"items": [{"id": r.id, "row_number": r.row_number, "raw": r.raw,
                       "validation_errors": r.validation_errors, "is_valid": r.is_valid,
                       "duplicate_candidate": r.duplicate_candidate} for r in rows],
            "total": total, "page": page, "size": size}


@app.post("/api/v1/imports/{batch_id}/commit")
def commit_import(batch_id: str, body: dict, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    require_role(user, WRITE_ROLES | DECIDE_ROLES)
    b = scoped(db, ImportBatch, user.org_id, batch_id)
    if b.status != "STAGED":
        raise HTTPException(409, f"batch cannot be committed from status {b.status}")
    org = db.get(Organization, user.org_id)
    if org and org.require_import_approval and b.uploaded_by == user.id and user.role not in ADMIN_ROLES:
        # Maker-checker: uploader cannot commit own import when policy on (owner/admin exempt bootstrap)
        raise HTTPException(403, "maker-checker: import uploader cannot commit this batch; a second operator must commit")
    if b.invalid_rows > 0 and not body.get("accept_invalid_excluded"):
        raise HTTPException(422, "batch has invalid rows; review them and pass accept_invalid_excluded=true to commit valid rows only (invalid rows are preserved, never imported)")
    created = commit_batch(db, b, user.id)
    b.status = "COMMITTED"; b.committed_by = user.id; b.committed_at = datetime.now(timezone.utc)
    db.add(Approval(org_id=user.org_id, entity_type="import_batch", entity_id=b.id,
                    actor_id=user.id, action="commit_import", reason=str(body.get("reason", ""))))
    append_audit(db, user.org_id, user.id, user.email, "import.committed", "import_batch", b.id,
                 reason=str(body.get("reason", "")), payload={"created_transactions": created})
    db.commit()
    return {"id": b.id, "status": b.status, "created_transactions": created}


# ---------- transactions ----------
@app.get("/api/v1/transactions")
def list_transactions(db: Session = Depends(get_db), user: User = Depends(get_current_user),
                      page: int = Query(1, ge=1), size: int = Query(100, ge=1, le=500),
                      currency: str | None = None, batch_id: str | None = None, q_text: str | None = None):
    query = select(NormalizedTransaction).where(NormalizedTransaction.org_id == user.org_id)
    if currency:
        query = query.where(NormalizedTransaction.currency == currency.upper())
    if batch_id:
        query = query.where(NormalizedTransaction.import_batch_id == batch_id)
    if q_text:
        query = query.where(NormalizedTransaction.external_reference.ilike(f"%{q_text}%"))
    total = db.execute(select(func.count()).select_from(query.subquery())).scalar()
    rows = db.execute(query.order_by(NormalizedTransaction.transaction_at.desc())
                      .offset((page - 1) * size).limit(size)).scalars().all()
    return {"items": [txn_dict(t) for t in rows], "total": total, "page": page, "size": size}


@app.get("/api/v1/transactions/{txn_id}")
def get_transaction(txn_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    t = scoped(db, NormalizedTransaction, user.org_id, txn_id)
    src = db.get(SourceRecord, t.source_record_id)
    return {**txn_dict(t), "source_record": {"raw": src.raw if src else None,
            "row_number": src.row_number if src else None,
            "validation_errors": src.validation_errors if src else None}}


# ---------- rules ----------
class RuleIn(BaseModel):
    name: str
    version: int
    config: dict = {}


def _decimal_setting(raw, name: str, allow_empty: bool = False) -> str:
    """Validate a rule decimal setting and return its exact decimal text
    (never float, never silent rounding)."""
    if raw is None or str(raw).strip() == "":
        if allow_empty:
            return "0"
        raise HTTPException(422, f"{name} is required")
    try:
        d = Decimal(str(raw).strip())
    except (InvalidOperation, ValueError):
        raise HTTPException(422, f"{name} must be a decimal number")
    if not d.is_finite() or d < 0:
        raise HTTPException(422, f"{name} must be a finite non-negative decimal")
    return format(d, "f")


@app.post("/api/v1/rules", status_code=201)
def create_rule(body: RuleIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    require_role(user, WRITE_ROLES)
    cfg = {"date_tolerance_days": 3, "reference_normalization": "trim",
           "fee_tolerance_amount": "0.00", "allow_unscoped_exact_sum": False,
           "auto_confirm_exact": True, "max_group_size": 4, "candidate_search_limit": 20000,
           "group_candidate_cap": 50, "suggest_unique_amount": True}
    incoming = dict(body.config or {})
    if "fee_tolerance_amount" in incoming:
        incoming["fee_tolerance_amount"] = _decimal_setting(incoming["fee_tolerance_amount"],
                                                             "fee_tolerance_amount")
    if incoming.get("fee_tolerance_by_currency") is not None:
        by_cur = incoming["fee_tolerance_by_currency"]
        if not isinstance(by_cur, dict):
            raise HTTPException(422, "fee_tolerance_by_currency must be an object {currency: amount}")
        norm_by_cur = {}
        for code, amount in by_cur.items():
            c = str(code or "").strip().upper()
            if not re.match(r"^[A-Z]{3}$", c) or db.get(Currency, c) is None:
                raise HTTPException(422, f"fee_tolerance_by_currency: unknown currency {code!r}")
            norm_by_cur[c] = _decimal_setting(amount, f"fee_tolerance_by_currency[{c}]")
        incoming["fee_tolerance_by_currency"] = norm_by_cur
    cfg.update(incoming)
    if not isinstance(cfg.get("fee_tolerance_amount"), str):
        cfg["fee_tolerance_amount"] = _decimal_setting(cfg.get("fee_tolerance_amount"), "fee_tolerance_amount")
    r = ReconciliationRule(org_id=user.org_id, name=body.name, version=body.version, config=cfg, created_by=user.id)
    db.add(r)
    try:
        db.flush()
    except Exception:
        db.rollback(); raise HTTPException(409, "rule name+version exists (rules are immutable versions)")
    append_audit(db, user.org_id, user.id, user.email, "rule.created", "reconciliation_rule", r.id,
                 payload={"name": body.name, "version": body.version})
    db.commit()
    return {"id": r.id, "name": r.name, "version": r.version, "config": r.config}


@app.get("/api/v1/rules")
def list_rules(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    rows = db.execute(select(ReconciliationRule).where(ReconciliationRule.org_id == user.org_id)
                      .order_by(ReconciliationRule.created_at.desc())).scalars().all()
    return [{"id": r.id, "name": r.name, "version": r.version, "config": r.config} for r in rows]


# ---------- runs ----------
class RunIn(BaseModel):
    rule_id: str
    left_batch_ids: list[str]
    right_batch_ids: list[str]
    async_mode: bool = False


@app.post("/api/v1/runs", status_code=201)
def create_run(body: RunIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    require_role(user, WRITE_ROLES)
    rule = scoped(db, ReconciliationRule, user.org_id, body.rule_id)
    for bid in body.left_batch_ids + body.right_batch_ids:
        b = scoped(db, ImportBatch, user.org_id, bid)
        if b.status != "COMMITTED":
            raise HTTPException(422, f"batch {bid} is not COMMITTED")
    if set(body.left_batch_ids) & set(body.right_batch_ids):
        raise HTTPException(422, "a batch cannot be on both sides")
    left = db.execute(select(NormalizedTransaction).where(
        NormalizedTransaction.org_id == user.org_id,
        NormalizedTransaction.import_batch_id.in_(body.left_batch_ids))).scalars().all()
    right = db.execute(select(NormalizedTransaction).where(
        NormalizedTransaction.org_id == user.org_id,
        NormalizedTransaction.import_batch_id.in_(body.right_batch_ids))).scalars().all()
    batches = {b.id: b for b in db.execute(select(ImportBatch).where(
        ImportBatch.id.in_(body.left_batch_ids + body.right_batch_ids))).scalars().all()}
    profiles = {p.id: p for p in db.execute(select(ImportProfile).where(
        ImportProfile.id.in_([b.profile_id for b in batches.values()]))).scalars().all()} if batches else {}
    snapshot = {
        "engine_version": ENGINE_VERSION,
        "rule_id": rule.id, "rule_name": rule.name, "rule_version": rule.version, "rule_config": rule.config,
        "currency_metadata_version": currency_metadata_version(db),
        "batches": [{"batch_id": b.id, "checksum": b.checksum, "profile_id": b.profile_id,
                     "profile_version": profiles[b.profile_id].version if b.profile_id in profiles else None}
                    for b in batches.values()],
        "left_txn_count": len(left), "right_txn_count": len(right),
    }
    run = ReconciliationRun(org_id=user.org_id, rule_id=rule.id, created_by=user.id,
                            left_batch_ids=body.left_batch_ids, right_batch_ids=body.right_batch_ids,
                            left_txn_ids=[t.id for t in left], right_txn_ids=[t.id for t in right],
                            status="RUNNING", engine_version=ENGINE_VERSION, snapshot=snapshot,
                            currency_metadata_version=currency_metadata_version(db))
    db.add(run); db.flush()
    if body.async_mode and not os.environ.get("VERCEL"):
        # Durable job: survives restarts; claimed by `python -m app.worker`.
        job = Job(org_id=user.org_id, run_id=run.id, job_type="reconciliation_run", status="QUEUED")
        db.add(job); db.flush()
        append_audit(db, user.org_id, user.id, user.email, "run.queued", "reconciliation_run", run.id,
                     payload={"async": True, "job_id": job.id})
        db.commit()
        from .queue import enqueue_job as _enqueue_job
        _enqueue_job(job.id)  # best-effort Redis wake-up; DB row + worker polling are authoritative
        return {"id": run.id, "status": "RUNNING", "control_totals": {},
                "candidate_search_truncated": False, "job_id": job.id}
    try:
        totals = run_reconciliation(db, run, list(left), list(right), rule.config or {})
        run.status = "COMPLETED"
    except Exception as e:
        run.status = "FAILED"; run.control_totals = {"error": str(e)}
        db.commit()
        raise HTTPException(500, f"reconciliation failed: {e}")
    append_audit(db, user.org_id, user.id, user.email, "run.completed", "reconciliation_run", run.id,
                 payload={"control_totals": totals})
    db.commit()
    return {"id": run.id, "status": run.status, "control_totals": run.control_totals,
            "candidate_search_truncated": run.candidate_search_truncated}


@app.get("/api/v1/system/metrics")
def system_metrics(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    require_role(user, ADMIN_ROLES | {"auditor"})
    org = user.org_id
    def cnt(model, *conds):
        q = select(func.count()).select_from(model).where(model.org_id == org, *conds)
        return db.execute(q).scalar()
    return {
        "users": cnt(User),
        "transactions": cnt(NormalizedTransaction),
        "import_batches": cnt(ImportBatch),
        "runs_total": cnt(ReconciliationRun),
        "runs_finalized": cnt(ReconciliationRun, ReconciliationRun.status == "FINALIZED"),
        "open_exceptions": cnt(ExceptionCase, ExceptionCase.status.notin_(["RESOLVED", "REJECTED"])),
        "audit_events": cnt(AuditEvent),
    }


@app.get("/api/v1/runs")
def list_runs(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    rows = db.execute(select(ReconciliationRun).where(ReconciliationRun.org_id == user.org_id)
                      .order_by(ReconciliationRun.created_at.desc()).limit(100)).scalars().all()
    return [{"id": r.id, "status": r.status, "rule_id": r.rule_id, "control_totals": r.control_totals,
             "candidate_search_truncated": r.candidate_search_truncated,
             "created_at": r.created_at.isoformat() if r.created_at else None} for r in rows]


def _run_or_404(db, org_id, run_id):
    return scoped(db, ReconciliationRun, org_id, run_id)


@app.get("/api/v1/runs/{run_id}")
def get_run(run_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    r = _run_or_404(db, user.org_id, run_id)
    return {"id": r.id, "status": r.status, "rule_id": r.rule_id, "control_totals": r.control_totals,
            "left_batch_ids": r.left_batch_ids, "right_batch_ids": r.right_batch_ids,
            "candidate_search_truncated": r.candidate_search_truncated,
            "created_by": r.created_by, "finalized_by": r.finalized_by}


@app.get("/api/v1/runs/{run_id}/matches")
def run_matches(run_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user),
                status_filter: str | None = None, page: int = Query(1, ge=1), size: int = Query(100, ge=1, le=500)):
    _run_or_404(db, user.org_id, run_id)
    q = select(MatchGroup).where(MatchGroup.run_id == run_id, MatchGroup.org_id == user.org_id)
    if status_filter:
        q = q.where(MatchGroup.status == status_filter)
    total = db.execute(select(func.count()).select_from(q.subquery())).scalar()
    rows = db.execute(q.order_by(MatchGroup.created_at).offset((page - 1) * size).limit(size)).scalars().all()
    out = []
    for g in rows:
        members = db.execute(select(MatchGroupMember).where(MatchGroupMember.group_id == g.id)).scalars().all()
        enriched = []
        for m in members:
            t = db.get(NormalizedTransaction, m.transaction_id)
            enriched.append({"transaction_id": m.transaction_id, "side": m.side,
                             "external_reference": t.external_reference if t else None,
                             "amount": money_str(t.signed_amount, t.currency) if t else None,
                             "currency": t.currency if t else None,
                             "transaction_type": t.transaction_type if t else None,
                             "fee_amount": money_str(t.fee_amount, t.currency) if t else None})
        out.append({"id": g.id, "classification": g.classification, "status": g.status,
                    "currency": g.currency, "left_total": money_str(g.left_total, g.currency),
                    "right_total": money_str(g.right_total, g.currency), "fee_total": money_str(g.fee_total, g.currency),
                    "evidence": g.evidence, "members": enriched})
    return {"items": out, "page": page, "size": size, "total": total}


@app.get("/api/v1/runs/{run_id}/candidates")
def run_candidates(run_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    _run_or_404(db, user.org_id, run_id)
    rows = db.execute(select(MatchCandidate).where(MatchCandidate.run_id == run_id,
                                                   MatchCandidate.org_id == user.org_id).limit(500)).scalars().all()
    return [{"id": c.id, "left_txn_id": c.left_txn_id, "right_txn_id": c.right_txn_id,
             "classification": c.classification, "evidence": c.evidence, "score_basis": c.score_basis} for c in rows]


@app.post("/api/v1/matches/{group_id}/confirm")
def confirm_match(group_id: str, body: dict, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Confirm an explicit, server-validated allocation — never a bare status flip.

    Body: {reason?, selected_left_ids?, selected_right_ids?}
    - AMBIGUOUS groups REQUIRE explicit selections (one validated allocation set).
    - SUGGESTED groups may omit selection (= proposed allocation) but any supplied
      selection is fully re-validated. Client totals/status are never trusted.
    Supported cardinalities: 1:1, 1:N, N:1 (N:M rejected). Exact balance required:
    sum(left) == sum(right), or gross == net + explicit fees of selected records.
    """
    from decimal import localcontext as _lc
    from .financial import FINANCIAL_CONTEXT as _FC
    require_role(user, DECIDE_ROLES)
    g = scoped(db, MatchGroup, user.org_id, group_id)
    run = db.get(ReconciliationRun, g.run_id)
    if run and run.status == "FINALIZED":
        raise HTTPException(409, "run is finalized; finalized runs are immutable")
    if g.status not in ("SUGGESTED", "AMBIGUOUS"):
        raise HTTPException(409, f"group in status {g.status} cannot be confirmed")
    org = db.get(Organization, user.org_id)
    if org and org.require_separation_of_duties and run and run.created_by == user.id and user.role not in ADMIN_ROLES:
        raise HTTPException(403, "maker-checker: run creator cannot confirm matches when separation of duties is on")
    members = db.execute(select(MatchGroupMember).where(MatchGroupMember.group_id == g.id)).scalars().all()
    member_ids = {"left": {m.transaction_id for m in members if m.side == "left"},
                  "right": {m.transaction_id for m in members if m.side == "right"}}
    is_ambiguous = g.status == "AMBIGUOUS" or g.classification == "AMBIGUOUS"
    sel_l_raw, sel_r_raw = body.get("selected_left_ids"), body.get("selected_right_ids")
    if is_ambiguous and (sel_l_raw is None or sel_r_raw is None):
        raise HTTPException(422, "ambiguous groups require explicit selected_left_ids and selected_right_ids")
    def _sel(raw, side):
        if raw is None:
            return sorted(member_ids[side])
        if not isinstance(raw, list) or not all(isinstance(x, str) for x in raw):
            raise HTTPException(422, f"selected_{side}_ids must be a list of transaction ids")
        if len(set(raw)) != len(raw):
            raise HTTPException(422, "duplicate ids in selection")
        if not set(raw) <= member_ids[side]:
            raise HTTPException(422, f"selected {side} ids are not members of this candidate group")
        return list(raw)
    sel_l, sel_r = _sel(sel_l_raw, "left"), _sel(sel_r_raw, "right")
    if not sel_l or not sel_r:
        raise HTTPException(422, "selection must include at least one transaction on each side")
    if len(sel_l) > 1 and len(sel_r) > 1:
        raise HTTPException(422, "N:M allocations are not supported (use 1:1, 1:N, or N:1)")
    def _load(ids):
        txns = []
        for tid in ids:
            t = db.get(NormalizedTransaction, tid)
            if t is None or t.org_id != user.org_id:
                raise HTTPException(422, f"transaction {tid} not found in your organization")
            txns.append(t)
        return txns
    left_txns, right_txns = _load(sel_l), _load(sel_r)
    currencies = {t.currency for t in left_txns + right_txns}
    if currencies != {g.currency}:
        raise HTTPException(422, f"selected currency {sorted(currencies)} does not match group currency {g.currency}")
    # Refund/reversal/chargeback-linked groups pair the ORIGINAL payment with its
    # inverse record: the settlement side must be a refund-type record and the
    # validated equation is left_sum + right_sum == 0 (exact opposite effect),
    # not type-matrix compatibility or same-sign equality.
    refund_linked = g.classification in ("REFUND_LINKED", "REVERSAL_LINKED", "CHARGEBACK_LINKED")
    if refund_linked:
        if not all(t.transaction_type in ("refund", "reversal", "chargeback") or has_refund_intent(t)
                   for t in right_txns):
            raise HTTPException(422, "refund/reversal-linked groups require refund, reversal, chargeback or "
                                     "refund-described settlement transactions on the settlement side")
    else:
        for lt in left_txns:
            for rt in right_txns:
                if not _types_compatible(lt.transaction_type, rt.transaction_type):
                    raise HTTPException(422, f"incompatible types {lt.transaction_type} vs {rt.transaction_type}")
    with _lc(_FC):
        left_sum = sum((t.signed_amount for t in left_txns), Decimal(0))
        right_sum = sum((t.signed_amount for t in right_txns), Decimal(0))
        fees = sum(((t.fee_amount or Decimal(0)) for t in left_txns + right_txns), Decimal(0))
        # A FEE_ADJUSTED group records the exact gross-net fee difference
        # (bank fees and/or fee tolerance consumed) on the group.
        group_fee = Decimal(g.fee_total or 0) if g.classification == "FEE_ADJUSTED" else Decimal(0)
        recorded_fee = group_fee if group_fee > fees else fees
    balanced = left_sum == right_sum or (recorded_fee > 0 and (left_sum >= 0) == (right_sum >= 0)
                                         and abs(left_sum) == abs(right_sum) + recorded_fee)
    if not balanced and refund_linked:
        balanced = (left_sum + right_sum == 0)
    if not balanced:
        raise HTTPException(422, f"unbalanced selection: left={left_sum} right={right_sum} fees={recorded_fee} ({g.currency})")
    existing = db.execute(select(MatchAllocation).where(
        MatchAllocation.run_id == g.run_id,
        MatchAllocation.transaction_id.in_(sel_l + sel_r))).scalars().first()
    if existing:
        raise HTTPException(409, "a selected transaction is already allocated to a confirmed group in this run")
    prev = g.status
    # Atomic compare-and-swap: concurrent confirm/reject cannot both win.
    res = db.execute(sa_update(MatchGroup).where(
        MatchGroup.id == g.id, MatchGroup.org_id == user.org_id,
        MatchGroup.status.in_(["SUGGESTED", "AMBIGUOUS"])).values(status="CONFIRMED"))
    if res.rowcount != 1:
        db.rollback()
        raise HTTPException(409, "group was already decided by another request")
    for t, side in [(t, "left") for t in left_txns] + [(t, "right") for t in right_txns]:
        db.add(MatchAllocation(org_id=user.org_id, run_id=g.run_id, group_id=g.id,
                               transaction_id=t.id, side=side,
                               amount=t.signed_amount, currency=t.currency))
    db.add(MatchDecision(org_id=user.org_id, group_id=g.id, actor_id=user.id, action="confirm",
                         reason=str(body.get("reason", "")), previous_status=prev, new_status="CONFIRMED"))
    db.add(Approval(org_id=user.org_id, entity_type="match_group", entity_id=g.id, actor_id=user.id,
                    action="approve", reason=str(body.get("reason", ""))))
    append_audit(db, user.org_id, user.id, user.email, "match.confirmed", "match_group", g.id,
                 reason=str(body.get("reason", "")),
                 payload={"selected_left_ids": sel_l, "selected_right_ids": sel_r,
                          "left_total": str(left_sum), "right_total": str(right_sum),
                          "fees": str(fees), "currency": g.currency})
    if run:
        recompute_run_totals(db, run)
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise HTTPException(409, "allocation conflict: a selected transaction was confirmed elsewhere concurrently")
    db.refresh(g)
    return {"id": g.id, "status": g.status, "selected_left_count": len(sel_l),
            "selected_right_count": len(sel_r), "left_total": money_str(left_sum, g.currency),
            "right_total": money_str(right_sum, g.currency)}


@app.post("/api/v1/matches/{group_id}/reject")
def reject_match(group_id: str, body: dict, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    require_role(user, DECIDE_ROLES)
    g = scoped(db, MatchGroup, user.org_id, group_id)
    run = db.get(ReconciliationRun, g.run_id)
    if run and run.status == "FINALIZED":
        raise HTTPException(409, "run is finalized; finalized runs are immutable")
    if g.status not in ("SUGGESTED", "AMBIGUOUS"):
        # CONFIRMED groups are immutable here; REJECTED is terminal.
        raise HTTPException(409, f"group in status {g.status} cannot be rejected")
    prev = g.status
    res = db.execute(sa_update(MatchGroup).where(
        MatchGroup.id == g.id, MatchGroup.org_id == user.org_id,
        MatchGroup.status.in_(["SUGGESTED", "AMBIGUOUS"])).values(status="REJECTED"))
    if res.rowcount != 1:
        db.rollback()
        raise HTTPException(409, "group was already decided by another request")
    db.add(MatchDecision(org_id=user.org_id, group_id=g.id, actor_id=user.id, action="reject",
                         reason=str(body.get("reason", "")), previous_status=prev, new_status="REJECTED"))
    append_audit(db, user.org_id, user.id, user.email, "match.rejected", "match_group", g.id,
                 reason=str(body.get("reason", "")))
    if run:
        recompute_run_totals(db, run)
    db.commit()
    db.refresh(g)
    return {"id": g.id, "status": g.status}


@app.get("/api/v1/runs/{run_id}/exceptions")
def run_exceptions(run_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user),
                   status_filter: str | None = None, page: int = Query(1, ge=1), size: int = Query(100, ge=1, le=500)):
    _run_or_404(db, user.org_id, run_id)
    q = select(ExceptionCase).where(ExceptionCase.run_id == run_id, ExceptionCase.org_id == user.org_id)
    if status_filter:
        q = q.where(ExceptionCase.status == status_filter)
    total = db.execute(select(func.count()).select_from(q.subquery())).scalar()
    rows = db.execute(q.order_by(ExceptionCase.created_at).offset((page - 1) * size).limit(size)).scalars().all()
    return {"items": [exc_dict(e) for e in rows], "total": total, "page": page, "size": size}


def exc_dict(e):
    return {"id": e.id, "type": e.ex_type, "severity": e.severity, "status": e.status,
            "currency": e.currency, "amount": money_str(e.amount, e.currency), "evidence": e.evidence,
            "assigned_to": e.assigned_to, "resolution": e.resolution,
            "run_id": e.run_id, "group_id": e.group_id}


@app.get("/api/v1/exceptions")
def list_exceptions(db: Session = Depends(get_db), user: User = Depends(get_current_user),
                    status_filter: str | None = None, page: int = Query(1, ge=1), size: int = Query(100, ge=1, le=500)):
    q = select(ExceptionCase).where(ExceptionCase.org_id == user.org_id)
    if status_filter:
        q = q.where(ExceptionCase.status == status_filter)
    total = db.execute(select(func.count()).select_from(q.subquery())).scalar()
    rows = db.execute(q.order_by(ExceptionCase.created_at.desc()).offset((page - 1) * size).limit(size)).scalars().all()
    return {"items": [exc_dict(e) for e in rows], "total": total, "page": page, "size": size}


class ExcAssign(BaseModel):
    assigned_to: str


@app.post("/api/v1/exceptions/{exc_id}/assign")
def assign_exception(exc_id: str, body: ExcAssign, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    require_role(user, DECIDE_ROLES | WRITE_ROLES)
    e = scoped(db, ExceptionCase, user.org_id, exc_id)
    scoped(db, User, user.org_id, body.assigned_to)
    e.assigned_to = body.assigned_to
    if e.status == "OPEN":
        e.status = "ASSIGNED"
    append_audit(db, user.org_id, user.id, user.email, "exception.assigned", "exception", e.id,
                 payload={"assigned_to": body.assigned_to})
    db.commit()
    return exc_dict(e)


class ExcResolve(BaseModel):
    resolution: str
    status: str = "RESOLVED"


@app.post("/api/v1/exceptions/{exc_id}/resolve")
def resolve_exception(exc_id: str, body: ExcResolve, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    require_role(user, DECIDE_ROLES)
    e = scoped(db, ExceptionCase, user.org_id, exc_id)
    if e.status in ("RESOLVED", "REJECTED"):
        raise HTTPException(409, "exception already closed; reopen first")
    if body.status not in ("RESOLVED", "REJECTED"):
        raise HTTPException(422, "status must be RESOLVED or REJECTED")
    if not body.resolution.strip():
        raise HTTPException(422, "resolution reason required")
    e.status = body.status; e.resolution = body.resolution
    e.resolved_by = user.id; e.resolved_at = datetime.now(timezone.utc)
    db.add(Approval(org_id=user.org_id, entity_type="exception", entity_id=e.id, actor_id=user.id,
                    action="approve" if body.status == "RESOLVED" else "reject", reason=body.resolution))
    append_audit(db, user.org_id, user.id, user.email, "exception.resolved", "exception", e.id,
                 reason=body.resolution, payload={"new_status": body.status})
    db.commit()
    return exc_dict(e)


@app.post("/api/v1/exceptions/{exc_id}/reopen")
def reopen_exception(exc_id: str, body: dict, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    require_role(user, DECIDE_ROLES)
    e = scoped(db, ExceptionCase, user.org_id, exc_id)
    if e.status not in ("RESOLVED", "REJECTED"):
        raise HTTPException(409, f"cannot reopen from {e.status}")
    e.status = "REOPENED"; e.resolved_by = None; e.resolved_at = None
    append_audit(db, user.org_id, user.id, user.email, "exception.reopened", "exception", e.id,
                 reason=str(body.get("reason", "")))
    db.commit()
    return exc_dict(e)


@app.post("/api/v1/exceptions/{exc_id}/comments", status_code=201)
def add_comment(exc_id: str, body: dict, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    require_role(user, WRITE_ROLES | DECIDE_ROLES)
    e = scoped(db, ExceptionCase, user.org_id, exc_id)
    text = str(body.get("body", "")).strip()
    if not text:
        raise HTTPException(422, "comment body required")
    c = Comment(org_id=user.org_id, exception_id=e.id, author_id=user.id, body=text)
    db.add(c); db.flush(); db.commit()
    return {"id": c.id, "body": c.body}


@app.get("/api/v1/exceptions/{exc_id}/comments")
def list_comments(exc_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    scoped(db, ExceptionCase, user.org_id, exc_id)
    rows = db.execute(select(Comment).where(Comment.exception_id == exc_id).order_by(Comment.created_at)).scalars().all()
    return [{"id": c.id, "author_id": c.author_id, "body": c.body,
             "created_at": c.created_at.isoformat() if c.created_at else None} for c in rows]


# ---------- adjustments ----------
class AdjustmentIn(BaseModel):
    amount: str
    currency: str
    reason: str
    run_id: str | None = None
    exception_id: str | None = None


@app.post("/api/v1/adjustments", status_code=201)
def create_adjustment(body: AdjustmentIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    require_role(user, WRITE_ROLES)
    cur = body.currency.upper()
    try:
        # Exact validated amount against DB currency metadata — never rounded.
        amt = validate_amount_for_currency(body.amount, cur, db=db)
    except FinancialError as e:
        raise HTTPException(422, str(e))
    if body.run_id:
        scoped(db, ReconciliationRun, user.org_id, body.run_id)
    if body.exception_id:
        scoped(db, ExceptionCase, user.org_id, body.exception_id)
    a = Adjustment(org_id=user.org_id, run_id=body.run_id, exception_id=body.exception_id,
                   amount=amt, currency=cur, reason=body.reason, status="PENDING_APPROVAL", created_by=user.id)
    db.add(a); db.flush()
    append_audit(db, user.org_id, user.id, user.email, "adjustment.created", "adjustment", a.id,
                 reason=body.reason, payload={"amount": str(amt), "currency": cur})
    db.commit()
    return {"id": a.id, "status": a.status, "amount": str(amt), "currency": cur}


@app.post("/api/v1/adjustments/{adj_id}/approve")
def approve_adjustment(adj_id: str, body: dict, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    require_role(user, DECIDE_ROLES)
    a = scoped(db, Adjustment, user.org_id, adj_id)
    if a.status != "PENDING_APPROVAL":
        raise HTTPException(409, f"adjustment in {a.status}")
    org = db.get(Organization, user.org_id)
    if org and org.require_separation_of_duties and a.created_by == user.id:
        raise HTTPException(403, "maker-checker: adjustment author cannot approve own adjustment")
    res = db.execute(sa_update(Adjustment).where(
        Adjustment.id == a.id, Adjustment.org_id == user.org_id,
        Adjustment.status == "PENDING_APPROVAL")
        .values(status="APPROVED", approved_by=user.id, decided_at=datetime.now(timezone.utc)))
    if res.rowcount != 1:
        db.rollback()
        raise HTTPException(409, "adjustment was already decided by another request")
    a.status = "APPROVED"
    db.add(Approval(org_id=user.org_id, entity_type="adjustment", entity_id=a.id, actor_id=user.id,
                    action="approve", reason=str(body.get("reason", ""))))
    append_audit(db, user.org_id, user.id, user.email, "adjustment.approved", "adjustment", a.id,
                 reason=str(body.get("reason", "")))
    db.commit()
    return {"id": a.id, "status": a.status}


@app.get("/api/v1/adjustments")
def list_adjustments(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    rows = db.execute(select(Adjustment).where(Adjustment.org_id == user.org_id)
                      .order_by(Adjustment.created_at.desc()).limit(200)).scalars().all()
    return [{"id": a.id, "amount": money_str(a.amount, a.currency), "currency": a.currency, "reason": a.reason,
             "status": a.status, "created_by": a.created_by, "approved_by": a.approved_by,
             "run_id": a.run_id, "exception_id": a.exception_id} for a in rows]


# ---------- finalize ----------
@app.post("/api/v1/runs/{run_id}/finalize")
def finalize_run(run_id: str, body: dict, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    require_role(user, DECIDE_ROLES)
    r = _run_or_404(db, user.org_id, run_id)
    if r.status == "FINALIZED":
        raise HTTPException(409, "run already finalized (duplicate finalization prevented)")
    if r.status != "COMPLETED":
        raise HTTPException(409, f"cannot finalize run in {r.status}")
    org = db.get(Organization, user.org_id)
    if org and org.require_separation_of_duties and r.created_by == user.id and user.role not in ADMIN_ROLES:
        raise HTTPException(403, "maker-checker: run creator cannot finalize own run")
    open_high = db.execute(select(func.count()).select_from(ExceptionCase).where(
        ExceptionCase.run_id == r.id, ExceptionCase.status.notin_(["RESOLVED", "REJECTED"]),
        ExceptionCase.severity == "high")).scalar()
    if open_high and not body.get("acknowledge_open_high_exceptions"):
        raise HTTPException(422, f"{open_high} high-severity exceptions still open; resolve them or acknowledge explicitly")
    suggested = db.execute(select(func.count()).select_from(MatchGroup).where(
        MatchGroup.run_id == r.id, MatchGroup.status == "SUGGESTED")).scalar()
    if suggested and not body.get("acknowledge_unconfirmed_suggestions"):
        raise HTTPException(422, f"{suggested} suggested matches unconfirmed; confirm/reject or acknowledge")
    res = db.execute(sa_update(ReconciliationRun).where(
        ReconciliationRun.id == r.id, ReconciliationRun.org_id == user.org_id,
        ReconciliationRun.status == "COMPLETED")
        .values(status="FINALIZED", finalized_by=user.id, finalized_at=datetime.now(timezone.utc)))
    if res.rowcount != 1:
        db.rollback()
        raise HTTPException(409, "run was already finalized or changed by another request")
    r.status = "FINALIZED"
    db.add(Approval(org_id=user.org_id, entity_type="reconciliation_run", entity_id=r.id, actor_id=user.id,
                    action="finalize", reason=str(body.get("reason", ""))))
    append_audit(db, user.org_id, user.id, user.email, "run.finalized", "reconciliation_run", r.id,
                 reason=str(body.get("reason", "")))
    db.commit()
    return {"id": r.id, "status": r.status}


# ---------- audit ----------
@app.get("/api/v1/audit")
def list_audit(db: Session = Depends(get_db), user: User = Depends(get_current_user),
               page: int = Query(1, ge=1), size: int = Query(100, ge=1, le=500)):
    q = select(AuditEvent).where(AuditEvent.org_id == user.org_id).order_by(AuditEvent.seq.desc())
    total = db.execute(select(func.count()).select_from(AuditEvent).where(AuditEvent.org_id == user.org_id)).scalar()
    rows = db.execute(q.offset((page - 1) * size).limit(size)).scalars().all()
    return {"items": [{"seq": e.seq, "actor": e.actor_label, "action": e.action,
                       "entity_type": e.entity_type, "entity_id": e.entity_id, "reason": e.reason,
                       "event_hash": e.event_hash, "prev_hash": e.prev_hash,
                       "created_at": e.created_at.isoformat() if e.created_at else None} for e in rows],
            "total": total, "page": page, "size": size}


@app.get("/api/v1/audit/verify")
def verify_audit(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return verify_chain(db, user.org_id)


def _anchor_record_dict(a: AuditAnchor) -> dict:
    return {"org_id": a.org_id, "seq": a.seq, "head_hash": a.head_hash,
            "prev_anchor_hash": a.prev_anchor_hash, "anchor_hash": a.anchor_hash,
            "anchored_at": a.anchored_at}


@app.post("/api/v1/audit/anchor")
def create_anchor(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    require_role(user, ADMIN_ROLES)
    head = db.execute(select(AuditEvent).where(AuditEvent.org_id == user.org_id)
                      .order_by(AuditEvent.seq.desc())).scalars().first()
    seq = head.seq if head else 0
    head_hash = head.event_hash if head else "0" * 64
    last = db.execute(select(AuditAnchor).order_by(AuditAnchor.created_at.desc(),
                                                   AuditAnchor.id.desc()).limit(1)).scalars().first()
    prev = last.anchor_hash if last else "0" * 64
    ts = datetime.now(timezone.utc).isoformat()
    anchor_hash = hashlib.sha256(f"{prev}|{user.org_id}|{seq}|{head_hash}|{ts}".encode()).hexdigest()
    row = AuditAnchor(org_id=user.org_id, seq=seq, head_hash=head_hash,
                      prev_anchor_hash=prev, anchor_hash=anchor_hash, anchored_at=ts)
    db.add(row)
    append_audit(db, user.org_id, user.id, user.email, "audit.anchored", "audit", "",
                 payload={"seq": seq, "anchor_hash": anchor_hash})
    db.commit()
    return _anchor_record_dict(row)


@app.get("/api/v1/audit/anchors")
def list_anchors(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    require_role(user, ADMIN_ROLES | {"auditor"})
    rows = db.execute(select(AuditAnchor).order_by(AuditAnchor.created_at.asc(),
                                                   AuditAnchor.id.asc())).scalars().all()
    prev = "0" * 64
    chain_valid = True
    out = []
    for row in rows:
        ln = _anchor_record_dict(row)
        expect = hashlib.sha256(
            f"{ln.get('prev_anchor_hash')}|{ln.get('org_id')}|{ln.get('seq')}|{ln.get('head_hash')}|{ln.get('anchored_at')}".encode()
        ).hexdigest()
        valid = bool(ln.get("prev_anchor_hash") == prev and expect == ln.get("anchor_hash"))
        chain_valid = chain_valid and valid
        if ln.get("org_id") == user.org_id:
            ev = db.execute(select(AuditEvent).where(AuditEvent.org_id == user.org_id,
                                                    AuditEvent.seq == ln.get("seq"))).scalars().first()
            db_matches = bool(ev and ev.event_hash == ln.get("head_hash")) if ln.get("seq") else ln.get("head_hash") == "0" * 64
            out.append({**ln, "chain_valid": valid, "db_head_matches": db_matches})
        prev = ln.get("anchor_hash") or prev
    return {"anchors": out, "chain_valid": chain_valid}


# ---------- reports & exports ----------
_NEG_NUMBER_RE = re.compile(r"^-\d[\d.,]*$")


def safe_csv_cell(v) -> str:
    """Neutralize spreadsheet formula injection while leaving purely negative
    numeric values (e.g. -120.00, -3200.00) untouched so Excel SUM() works."""
    s = "" if v is None else str(v)
    stripped = s.lstrip(" \t")
    if stripped.startswith("-") and _NEG_NUMBER_RE.match(stripped):
        return s
    if stripped.startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + s
    return s


@app.get("/api/v1/reports/overview")
def overview(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    org = user.org_id
    txn_count = db.execute(select(func.count()).select_from(NormalizedTransaction).where(NormalizedTransaction.org_id == org)).scalar()
    matched_value = Decimal(0)
    # confirmed match left totals
    for (amt,) in db.execute(select(MatchGroup.left_total).where(MatchGroup.org_id == org, MatchGroup.status == "CONFIRMED")).all():
        matched_value += Decimal(amt)
    exc_open = db.execute(select(func.count()).select_from(ExceptionCase).where(
        ExceptionCase.org_id == org, ExceptionCase.status.notin_(["RESOLVED", "REJECTED"]))).scalar()
    pending_adj = db.execute(select(func.count()).select_from(Adjustment).where(
        Adjustment.org_id == org, Adjustment.status == "PENDING_APPROVAL")).scalar()
    pending_suggested = db.execute(select(func.count()).select_from(MatchGroup).where(
        MatchGroup.org_id == org, MatchGroup.status == "SUGGESTED")).scalar()
    batches = db.execute(select(func.count()).select_from(ImportBatch).where(ImportBatch.org_id == org)).scalar()
    runs = db.execute(select(ReconciliationRun).where(ReconciliationRun.org_id == org)
                      .order_by(ReconciliationRun.created_at.desc()).limit(5)).scalars().all()
    totals_by_cur = {}
    for cur, amt in db.execute(select(NormalizedTransaction.currency, func.sum(NormalizedTransaction.signed_amount))
                                .where(NormalizedTransaction.org_id == org).group_by(NormalizedTransaction.currency)).all():
        totals_by_cur[cur] = money_str(amt, cur)  # quantized to currency scale, no DB-scale zeros
    return {"total_transactions": txn_count, "import_batches": batches,
            "confirmed_matched_value_sum_mixed_currencies_note": "sum across currencies is informational only; per-currency totals below are authoritative",
            "confirmed_matched_value_informational": format(Decimal(matched_value).normalize(), "f"),
            "totals_by_currency": totals_by_cur,
            "open_exceptions": exc_open, "pending_adjustments": pending_adj,
            "pending_suggested_matches": pending_suggested,
            "recent_runs": [{"id": r.id, "status": r.status, "control_totals": r.control_totals,
                             "created_at": r.created_at.isoformat() if r.created_at else None,
                             "left_count": (r.control_totals or {}).get("left_count"),
                             "matched_left_count": (r.control_totals or {}).get("matched_left_count"),
                             "unmatched_left_count": (r.control_totals or {}).get("unmatched_left_count")} for r in runs]}


@app.get("/api/v1/runs/{run_id}/export.csv")
def export_run(run_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    require_role(user, WRITE_ROLES | DECIDE_ROLES | {"auditor"})
    _run_or_404(db, user.org_id, run_id)
    groups = db.execute(select(MatchGroup).where(MatchGroup.run_id == run_id)).scalars().all()
    excs = db.execute(select(ExceptionCase).where(ExceptionCase.run_id == run_id)).scalars().all()
    buf = io.StringIO()
    import csv as _csv
    w = _csv.writer(buf, lineterminator="\n")
    # One consistent table for Excel analysis: record_type distinguishes rows
    # (GROUP / EXCEPTION); evidence is serialized as standard JSON (null/true).
    w.writerow(["record_type", "record_id", "group_id", "exception_id", "classification",
                "exception_type", "severity", "status", "currency", "left_total", "right_total",
                "fee_total", "amount", "evidence"])
    for g in groups:
        w.writerow([safe_csv_cell("GROUP"), safe_csv_cell(g.id), safe_csv_cell(g.id), "",
                    safe_csv_cell(g.classification), "", "", safe_csv_cell(g.status),
                    safe_csv_cell(g.currency), safe_csv_cell(money_str(g.left_total, g.currency)),
                    safe_csv_cell(money_str(g.right_total, g.currency)),
                    safe_csv_cell(money_str(g.fee_total, g.currency)), "",
                    safe_csv_cell(json.dumps(g.evidence or {}, ensure_ascii=False, sort_keys=True))])
    for e in excs:
        w.writerow([safe_csv_cell("EXCEPTION"), safe_csv_cell(e.id),
                    safe_csv_cell(e.group_id or ""), safe_csv_cell(e.id), "", safe_csv_cell(e.ex_type),
                    safe_csv_cell(e.severity), safe_csv_cell(e.status), safe_csv_cell(e.currency or ""),
                    "", "", "", safe_csv_cell(money_str(e.amount, e.currency)),
                    safe_csv_cell(json.dumps(e.evidence or {}, ensure_ascii=False, sort_keys=True))])
    db.add(ExportRecord(org_id=user.org_id, run_id=run_id, created_by=user.id, row_count=len(groups) + len(excs)))
    append_audit(db, user.org_id, user.id, user.email, "export.generated", "reconciliation_run", run_id,
                 payload={"rows": len(groups) + len(excs)})
    db.commit()
    return PlainTextResponse(buf.getvalue(), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="run-{run_id}.csv"'})


# ---------- SPA static serving (single-origin; eliminates dev-proxy 404s) ----------
# When the built frontend exists (frontend/dist, or $FRONTEND_DIST), the API
# serves it. This catch-all MUST stay last so real API routes win. Unknown
# /api/* paths return a JSON 404 (never the SPA shell).
from pathlib import Path as _Path
from fastapi.responses import FileResponse as _FileResponse, JSONResponse as _JSONResponse

_FRONTEND_DIST = _Path(os.environ.get(
    "FRONTEND_DIST", str(_Path(__file__).resolve().parents[2] / "frontend" / "dist")))


@app.get("/{full_path:path}", include_in_schema=False)
def serve_spa(full_path: str):
    if full_path.startswith("api/") or full_path in ("health", "ready", "docs", "openapi.json"):
        return _JSONResponse({"detail": "Not Found"}, status_code=404)
    candidate = (_FRONTEND_DIST / full_path).resolve() if full_path else _FRONTEND_DIST / "index.html"
    if full_path and candidate.is_file() and str(candidate).startswith(str(_FRONTEND_DIST.resolve())):
        return _FileResponse(candidate)
    index = _FRONTEND_DIST / "index.html"
    if index.is_file():
        return _FileResponse(index)
    return _JSONResponse(
        {"detail": "Frontend not built. Run: npm run build --prefix frontend (or use the Vite dev server on :5173)."},
        status_code=404)
