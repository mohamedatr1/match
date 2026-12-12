# SECURITY.md

## Implemented controls
- Passwords: PBKDF2-HMAC-SHA256 (240k iterations, per-user salt). Tokens: HMAC-signed, expiring bearer tokens; API keys stored only as SHA-256 hashes, shown once, revocable.
- Authorization: backend role checks on every mutating endpoint; strict `org_id` scoping (cross-tenant ⇒ 404, adversarially tested). Maker–checker separation of duties for import commit, match confirmation, adjustment approval, and finalization.
- Uploads: extension + content sniffing, 10 MB default cap (`MAX_FILE_BYTES`), checksum + UNIQUE(org,checksum) duplicate-upload rejection, server-generated storage paths (user filenames sanitized, traversal-safe), macros rejected, XLSX zip/entry/size guards, row/column/cell limits, formula cells rejected (never evaluated).
- Exports: CSV formula-injection escaping (`'=`/`+`/`-`/`@` prefixing), tested.
- SQL injection: ORM parameterized queries throughout. CORS allowlist via env. No PAN/CVV fields anywhere.
- Secrets via environment (`MATCH_SECRET`, DB credentials); `.env.example` contains placeholders only. Demo seed credentials are synthetic and must be changed/removed for real use.

## Residual risks / required production steps
- Terminate TLS at a reverse proxy; set `MATCH_SECRET` to a long random value; rotate DB credentials.
- Audit chain is application-level tamper-evidence, not legal immutability (see AUDIT_DESIGN.md).
- Original-file storage volume must be encrypted at rest and backed up (OPERATIONS.md).
- Rate limiting at the edge proxy is recommended for public deployments (app-level auth still required).
- No WAF/SSO implemented; integrate your IdP at the proxy if needed.
