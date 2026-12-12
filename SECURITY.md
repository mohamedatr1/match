# SECURITY.md

## Implemented controls
- Passwords: PBKDF2-HMAC-SHA256 (240k iterations, per-user salt), minimum length 10. Tokens: HMAC-signed, expiring, **versioned for revocation** (`token_version`; change-password and logout revoke all prior tokens/sessions). API keys stored only as SHA-256 hashes, shown once, revocable.
- Browser sessions: HttpOnly `match_session` cookie (SameSite=Lax, Secure in production) + double-submit CSRF cookie/header on mutations. Bearer/API-key auth remains for programmatic clients.
- Login throttling: 5 failures / 5 minutes per email → HTTP 429 (in-process, single-node; front with edge limiting at scale).
- Fail-fast config: with `ENVIRONMENT=production`, startup refuses a missing/short/default `MATCH_SECRET`.
- HTTP hardening: `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: same-origin`, restrictive CSP on app/API responses, `X-Request-ID` on every response (echoed or generated; propagated into audit correlation ids) with duration logging.
- Audit concurrency: PostgreSQL per-org advisory lock around chain appends + `UNIQUE(org_id, seq)`.
- Authorization: backend role checks on every mutating endpoint; strict `org_id` scoping (cross-tenant ⇒ 404, adversarially tested). Maker–checker separation of duties for import commit, match confirmation, adjustment approval, and finalization.
- Uploads: extension + content sniffing, 10 MB default cap (`MAX_FILE_BYTES`), checksum + UNIQUE(org,checksum) duplicate-upload rejection, server-generated storage paths (user filenames sanitized, traversal-safe), macros rejected, XLSX zip/entry/size guards, row/column/cell limits, formula cells rejected (never evaluated).
- Exports: CSV formula-injection escaping (`'=`/`+`/`-`/`@` prefixing), tested.
- SQL injection: ORM parameterized queries throughout. CORS allowlist via env. No PAN/CVV fields anywhere.
- Secrets via environment (`MATCH_SECRET`, DB credentials); `.env.example` contains placeholders only. Demo seed credentials are synthetic and must be changed/removed for real use.

## Residual risks / required production steps
- Terminate TLS at a reverse proxy; set `MATCH_SECRET` to a long random value (`ENVIRONMENT=production` enforces this at startup); rotate DB credentials.
- Audit chain is application-level tamper-evidence, not legal immutability (see AUDIT_DESIGN.md).
- Original-file storage volume must be encrypted at rest and backed up (OPERATIONS.md).
- Login throttling is in-process (single node). For multi-instance deployments, move it (and async run execution) to shared infra (Redis/queue) and add edge rate limiting/WAF.
- No MFA/SSO/password-reset-by-email implemented; integrate your IdP at the proxy or add them before internet-facing deployment with sensitive data.
