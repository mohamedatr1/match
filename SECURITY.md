# SECURITY.md

## Implemented controls
- Passwords: PBKDF2-HMAC-SHA256 (240k iterations, per-user salt), minimum length 10. Tokens: HMAC-signed, expiring, **versioned for revocation** (`token_version`; change-password and logout revoke all prior tokens/sessions). API keys stored only as SHA-256 hashes, shown once, revocable.
- Browser sessions: HttpOnly `match_session` cookie (SameSite=Lax, Secure in production) + double-submit CSRF cookie/header on mutations. Bearer/API-key auth remains for programmatic clients.
- Login throttling: 5 failures / 5 minutes per email → HTTP 429, **DB-backed** (`rate_limit_events`, shared across instances).
- Fail-fast config: with `ENVIRONMENT=production`, startup refuses a missing/short/default `MATCH_SECRET`.
- HTTP hardening: `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: same-origin`, restrictive CSP on app/API responses, `X-Request-ID` on every response (echoed or generated; propagated into audit correlation ids) with duration logging.
- Audit concurrency: PostgreSQL per-org advisory lock around chain appends + `UNIQUE(org_id, seq)`.
- Authorization: backend role checks on every mutating endpoint; strict `org_id` scoping (cross-tenant ⇒ 404, adversarially tested). Maker–checker separation of duties for import commit, match confirmation, adjustment approval, and finalization.
- Uploads: extension + content sniffing, 10 MB default cap (`MAX_FILE_BYTES`), checksum + UNIQUE(org,checksum) duplicate-upload rejection, server-generated storage paths (user filenames sanitized, traversal-safe), macros rejected, XLSX zip/entry/size guards, row/column/cell limits, formula cells rejected (never evaluated).
- Exports: CSV formula-injection escaping (`'=`/`+`/`-`/`@` prefixing), tested.
- SQL injection: ORM parameterized queries throughout. CORS allowlist via env. No PAN/CVV fields anywhere.
- Secrets via environment (`MATCH_SECRET`, DB credentials); `.env.example` contains placeholders only. Demo seed credentials are synthetic and must be changed/removed for real use.

## SSO, MFA, queue & backup controls (2026-12-12 addendum)
- **SSO (OIDC authorization-code flow):** `GET /auth/sso/login` → provider; callback verifies RS256 `id_token` against the provider JWKS (signature, issuer, audience, expiry, nonce, state cookie), provisions/links users by `(provider, subject)` (role from `SSO_DEFAULT_ROLE`, default least-privilege `read_only`), org resolved via `tid`/`org_id` claim → `SSO_DEFAULT_ORG_ID` → `SSO_ORG_DOMAIN_MAP`. Verified end-to-end against a local fake IdP issuing real signed JWTs (`test_sso_mfa.py`). Not yet exercised against a real tenant (Azure/Google/etc.) — requires your IdP registration (`SSO_ISSUER_URL`, `SSO_CLIENT_ID/SECRET`, `SSO_REDIRECT_URI`, org mapping).
- **MFA:** TOTP (RFC 6238 SHA-1, ±1 window) with Fernet-encrypted secrets (key derived from `MATCH_SECRET`), 10 single-use hashed recovery codes, password+MFA login gate (`mfa_required` → short-lived MFA token → verify), disable requires authenticator code or password. Setup/confirm/disable in Settings.
- **External queue:** durable DB jobs remain authoritative; optional Redis transport (`REDIS_URL`) wakes workers via lists (`app/queue.py`) with delayed-requeue for ineligible jobs. **Verified against a real Redis server** (redis-server 5.0.14 locally + `redis:7` service in CI, RESP2 pinned for pre-6 servers); DB polling fallback keeps correctness without Redis.
- **WAL backups:** `scripts/wal_backup.py` (base backups + WAL switch + retention pruning; `daemon` mode for hourly/daily automation) over a cluster configured with `wal_level=replica`, `archive_mode=on`. PITR drill (`wal_restore_verify.py`) executed: base backup → post-backup writes → WAL archive → hard stop → restore → replay → verified. Automate scheduling + off-site copies in production.

## Residual risks / required production steps
- Terminate TLS at a reverse proxy; set `MATCH_SECRET` to a long random value (`ENVIRONMENT=production` enforces this at startup); rotate DB credentials.
- Audit chain is application-level tamper-evidence, not legal immutability (see AUDIT_DESIGN.md).
- Original-file storage volume must be encrypted at rest and backed up (OPERATIONS.md).
- Login throttling is DB-backed (multi-instance safe); still add edge rate limiting/WAF for internet-facing deployments.
- Org-level MFA enforcement exists (`require_mfa` policy with enroll-scoped restricted tokens: unenrolled users can only reach enrollment endpoints until MFA is configured — tested). Password reset exists (token via email when `SMTP_HOST` configured; dev returns the token locally). SSO needs your IdP tenant registration before first use (see addendum above).
