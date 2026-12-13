# OPERATIONS.md

## Install (native, no Docker — verified path)
```powershell
.\start.bat        # builds UI; serves API+UI on http://127.0.0.1:8011 (first run: migrations + demo seed)
```
Health `/health`, readiness `/ready`, API docs `/docs` — all on :8011. Dev mode: `.\scripts\start.ps1 -Dev` (UI :5174).

## Install (Docker Compose, optional)
```bash
cp .env.example .env   # set MATCH_SECRET (long random) + POSTGRES_PASSWORD
docker compose up --build
```
Frontend http://localhost:5174 · API http://localhost:8011/docs.

## Install (local dev, manual)
See README.md. SQLite via `DATABASE_URL=sqlite:///./match.db` + `alembic upgrade head`; seed with `python -m app.seed` (synthetic demo account — change/remove for real use).

## Live verification after starting
```powershell
.\.venv\Scripts\python scripts\e2e_live.py   # 25 checks: SPA serving, auth, import, run, approvals, finalize, export, audit
```

## Configuration
`DATABASE_URL`, `MATCH_SECRET` (≥32 random chars, **enforced at startup when `ENVIRONMENT=production`**), `ENVIRONMENT` (`development`|`production`; production also makes session cookies `Secure`), `MATCH_STORAGE_DIR`, `TOKEN_TTL_SECONDS`, `MAX_FILE_BYTES`, `MAX_ROWS`, `MAX_COLUMNS`, `CORS_ORIGINS`.
Optional enterprise integrations:
- **SSO:** `SSO_ISSUER_URL`, `SSO_CLIENT_ID`, `SSO_CLIENT_SECRET`, `SSO_REDIRECT_URI` (defaults to `<base>/api/v1/auth/sso/callback`), `SSO_PROVIDER_NAME`, `SSO_DEFAULT_ORG_ID` or `SSO_ORG_DOMAIN_MAP` (JSON `{"domain": "org-uuid"}`), `SSO_DEFAULT_ROLE` (default `read_only`), `SSO_SCOPES`.
- **Queue:** `REDIS_URL` (optional; workers wake via Redis lists, DB remains authoritative), `WORKER_PER_ORG_CONCURRENCY` (2), `WORKER_LEASE_SECONDS` (120).
- **WAL backups:** `python scripts/wal_backup.py daemon --db-url ... --backup-dir ... --interval-seconds 86400 --retain-days 7` (see SECURITY.md addendum for cluster prerequisites; drill: `scripts/wal_restore_verify.py`).

## Verification commands (no Docker)
```powershell
.\.venv\Scripts\python scripts\pg_verify.py        # real PostgreSQL (embedded): alembic from empty + full suite
node frontend\browser_smoke.mjs                    # Playwright + installed Brave/Chrome/Edge
.\.venv\Scripts\python scripts\e2e_live.py         # HTTP E2E vs running :8011 server
```

## Day-2 operations
- **Metrics:** `GET /api/v1/system/metrics` (owner/admin/auditor) — org-scoped counts.
- **Async runs:** `POST /runs` with `"async_mode": true` durably enqueues a job (survives restarts) and returns `RUNNING` + `job_id`; poll `GET /runs/{id}` until `COMPLETED`/`FAILED`. Workers: `python -m app.worker` (systemd unit in `deploy/`); with `REDIS_URL` set they wake via Redis lists, otherwise DB polling — either way exactly-once execution is guarded by atomic claims + idempotent execution.
- **Sessions:** users change passwords via `POST /auth/change-password` (revokes all other sessions); `POST /auth/logout` revokes everything including API bearer tokens.
- **Tracing:** every response carries `X-Request-ID`; audit events from that request share it as correlation id. Server logs one line per request (method, path, status, ms, rid).

## Runbook essentials
- **Migrations:** `alembic upgrade head` (backend container does this on start). Downgrade: `alembic downgrade -1` (baseline migration drops all tables — take a backup first).
- **Audit verification:** `GET /api/v1/audit/verify` (any authenticated user) or call `app.audit.verify_chain`.
- **Backup:** `pg_dump` the `match` database **and** snapshot the file-storage volume (`match-files`) together — originals are evidence. Encrypt backups at rest.
- **Restore (executed drill):** `python scripts/backup_restore_verify.py` — seeds cluster A via API, `pg_dump`s it + snapshots storage, restores into a clean cluster B, and verifies login, counts, control totals (identical), audit chain, currency versions, and stored-file checksums. Measured on the drill dataset (11 transactions): dump ~0.2–0.8s, restore ~3–7s. **WAL PITR also verified** (`scripts/wal_restore_verify.py`): base backup → post-backup writes → WAL archived → hard stop → restore → replay to promotion, all post-backup transactions recovered. **Automation installed:** `scripts/wal_backup.py` (base backups + WAL switch + retention pruning; `daemon` mode) scheduled daily via Windows task `Match WAL Backup` (registered + executed on this machine against the persistent `.pgprod` cluster) or systemd units in `deploy/` (`match-backup.timer`); copy backups/WAL archive off-host for production RPO. Manual restore: start empty Postgres, restore dump (schema included), remount storage, `alembic upgrade head` (no-op), then verify as above.
- **Background worker:** `python -m app.worker` (separate process/service; `--once` for one job). Jobs are PostgreSQL rows with leases/heartbeats/retries/dead-letter; per-org concurrency default 2 (`WORKER_PER_ORG_CONCURRENCY`). Async run submission: `POST /runs {"async_mode": true, ...}` → poll run status. **Claim semantics:** one authoritative DB claim (org lock + CAS, fencing generation, DB-time `available_at`/lease checks on PostgreSQL) shared by DB polling and the Redis wake-up transport (`REDIS_URL`); ineligible Redis wake-ups are delayed-requeued, never discarded or executed early. Soak: `scripts/soak_test.py` (multi-worker/multi-org against shared PostgreSQL).
- **Demo workspace:** `python -m app.demo_seed [--reset]` builds a labeled **SYNTHETIC DEMO DATA** workspace (3 sign conventions, exact/fee/partial/ambiguous/refund cases, maker–checker history) via the real APIs; refused under `ENVIRONMENT=production`. See `PORTFOLIO_DEMO_GUIDE.md`.
- **Off-site backups:** `python scripts/offsite_backup.py create ...` produces an encrypted (Fernet) bundle + sha256 manifest of base backup + archived WAL; `inspect` decrypts/lists. Schedule it like the base-backup task and copy bundles off-host.
- **TLS:** terminate HTTPS at your reverse proxy (nginx/ALB) in front of the frontend container; the API container stays private.
- **Logs/metrics:** structured JSON-ish app logs go to stdout (12-factor); scrape `/health`+`/ready`; export generation and audit events provide business metrics (ExportRecord rows).
- **Retention:** configure at the storage/database layer (no auto-delete of financial records exists by design); deletion, if legally required, must be a documented, audited procedure — never ad-hoc row deletes.
- **Upgrade/rollback:** take backup → build new image → `alembic upgrade head` → smoke test (login, import a synthetic file, verify audit) → rollback = previous image + pre-upgrade backup restore.

## Production checklist
Long random `MATCH_SECRET`; strong DB password; TLS; encrypted volumes/backups; CORS allowlist set to your origin; demo seed account removed; audit head-hash anchored externally if tamper-resistance beyond app-level is required; restore rehearsed once.
