import base64, hashlib, hmac, json, os, re, secrets, time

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


def create_token(user_id: str, org_id: str, role: str, token_version: int = 1, scope: str | None = None) -> str:
    payload = {"sub": user_id, "org": org_id, "role": role, "ver": token_version,
               "exp": int(time.time()) + TOKEN_TTL_SECONDS}
    if scope:
        payload["scope"] = scope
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


def sign_data(payload: dict) -> str:
    body = _b64(json.dumps(payload, separators=(",", ":")).encode())
    sig = _b64(hmac.new(SECRET.encode(), body.encode(), hashlib.sha256).digest())
    return f"{body}.{sig}"


def verify_data(token: str) -> dict | None:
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


def make_mfa_token(user_id: str) -> str:
    return sign_data({"purpose": "mfa", "sub": user_id, "exp": int(time.time()) + 300})


# ---------------- TOTP (RFC 6238, SHA-1) + encrypted secrets ----------------
def _fernet():
    from cryptography.fernet import Fernet
    key = base64.urlsafe_b64encode(hashlib.sha256(SECRET.encode()).digest())
    return Fernet(key)


def encrypt_secret(plain: str) -> str:
    return _fernet().encrypt(plain.encode()).decode()


def decrypt_secret(enc: str) -> str:
    return _fernet().decrypt(enc.encode()).decode()


def generate_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def totp_code(secret_b32: str, timestamp: float | None = None, period: int = 30, digits: int = 6) -> str:
    if timestamp is None:
        timestamp = time.time()
    counter = int(timestamp // period)
    key = base64.b32decode(secret_b32 + "=" * (-len(secret_b32) % 8))
    msg = counter.to_bytes(8, "big")
    digest = hmac.new(key, msg, hashlib.sha1).digest()  # RFC 6238 SHA-1: authenticator-app compatible
    offset = digest[-1] & 0x0F
    code_int = (int.from_bytes(digest[offset:offset + 4], "big") & 0x7FFFFFFF) % (10 ** digits)
    return str(code_int).zfill(digits)


def totp_verify(secret_b32: str, code: str, timestamp: float | None = None, window: int = 1) -> bool:
    if timestamp is None:
        timestamp = time.time()
    code = (code or "").strip().replace(" ", "")
    if not re.fullmatch(r"\d{6}", code):
        return False
    for shift in range(-window, window + 1):
        if hmac.compare_digest(totp_code(secret_b32, timestamp + shift * 30), code):
            return True
    return False


def generate_recovery_codes(n: int = 10) -> list[str]:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    codes = []
    for _ in range(n):
        raw = "".join(secrets.choice(alphabet) for _ in range(8))
        codes.append(f"{raw[:4]}-{raw[4:]}")
    return codes


def hash_recovery_code(code: str) -> str:
    return hashlib.sha256(code.upper().replace("-", "").encode()).hexdigest()


def hash_api_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def new_api_key() -> str:
    return "mk_" + secrets.token_urlsafe(32)
