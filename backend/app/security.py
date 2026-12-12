import base64, hashlib, hmac, json, os, secrets, time

ENVIRONMENT = os.environ.get("ENVIRONMENT", "development")
SECRET = os.environ.get("MATCH_SECRET", "dev-only-change-me-in-production-please-set-env")
_DEV_SECRET = "dev-only-change-me-in-production-please-set-env"


def validate_runtime_secret() -> None:
    """Fail fast in production: the built-in dev secret must never sign tokens
    in a real deployment, and the secret must be long."""
    import os as _os
    env = _os.environ.get("ENVIRONMENT", "development")
    secret = _os.environ.get("MATCH_SECRET", "")
    if env == "production":
        if not secret or secret == _DEV_SECRET or len(secret) < 32:
            raise RuntimeError(
                "MATCH_SECRET must be set to a random value of at least 32 characters "
                "when ENVIRONMENT=production")
TOKEN_TTL_SECONDS = int(os.environ.get("TOKEN_TTL_SECONDS", "3600"))


def hash_password(pw: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, 240_000)
    return base64.b64encode(salt).decode() + "$" + base64.b64encode(dk).decode()


def verify_password(pw: str, stored: str) -> bool:
    try:
        salt_b64, dk_b64 = stored.split("$", 1)
        dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), base64.b64decode(salt_b64), 240_000)
        return hmac.compare_digest(dk, base64.b64decode(dk_b64))
    except Exception:
        return False


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def create_token(user_id: str, org_id: str, role: str, token_version: int = 1) -> str:
    payload = {"sub": user_id, "org": org_id, "role": role, "ver": token_version,
               "exp": int(time.time()) + TOKEN_TTL_SECONDS}
    body = _b64(json.dumps(payload, separators=(",", ":")).encode())
    sig = _b64(hmac.new(SECRET.encode(), body.encode(), hashlib.sha256).digest())
    return f"{body}.{sig}"


def verify_token(token: str) -> dict | None:
    try:
        body, sig = token.split(".", 1)
        expect = _b64(hmac.new(SECRET.encode(), body.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, expect):
            return None
        payload = json.loads(_unb64(body))
        if payload.get("exp", 0) < time.time():
            return None
        return payload
    except Exception:
        return None


def hash_api_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def new_api_key() -> str:
    return "mk_" + secrets.token_urlsafe(32)
