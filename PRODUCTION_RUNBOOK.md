# Production Runbook — match.mbattari.com

## Architecture
- **Frontend**: Vite/React static service (`frontend/`) on Vercel CDN.
- **Backend**: FastAPI on Vercel Functions (`backend/`, entrypoint `app.main:app`), `maxDuration` default platform limit.
- **Database**: Neon Postgres (`match-db`, free plan, `fra1`) connected via Vercel Marketplace integration; app reads `DATABASE_URL` (pooled) and normalizes `postgres://` / `postgresql://` to `psycopg` v3. Migrations were applied with `DATABASE_URL_UNPOOLED`.
- **Upload evidence**: original file bytes stored in `import_batches.original_bytes` (`MATCH_STORAGE_BACKEND=db`) because Vercel Functions have no writable persistent disk.
- **Audit anchors**: stored in `audit_anchors` table (DB-backed for serverless).
- **Deploy**: pushing to `main` on `github.com/mohamedatr1/match` auto-deploys production.
- **Domain/SSL**: `match.mbattari.com` attached to Vercel project `match`; DNS CNAME `match → 96bcfc5688fc398a.vercel-dns-017.com` at Namecheap; Vercel cert auto-issued (+ reissued via `vercel certs issue match.mbattari.com` if needed).

## Environment variables (Vercel project `match`)
| Name | Purpose |
|---|---|
| `DATABASE_URL`, `PG*` | Provisioned by Neon integration (do not edit manually) |
| `ENVIRONMENT=production` | Enables secure cookies, disables dev reset-token output, disables public API docs |
| `MATCH_SECRET` | ≥32-char random token signing secret (rotate by changing value → all sessions invalid) |
| `MATCH_STORAGE_BACKEND=db` | Store original uploads in Postgres |
| `TOKEN_TTL_SECONDS=43200` | Session lifetime (12 h) |
| `MAX_FILE_BYTES=4000000` | Upload cap below Vercel's 4.5 MB request-body limit |
| `CORS_ORIGINS=https://match.mbattari.com,http://localhost:5174` | CORS allowlist (same-origin browser calls) |
| `APP_BASE_URL=https://match.mbattari.com` | Base URL for password-reset links |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_SECURITY` (`starttls`/`ssl`/`none`), `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM` | Password-reset email delivery (required for production reset emails) |
| `SENTRY_DSN`, `SENTRY_TRACES_SAMPLE_RATE` | Optional error monitoring (sentry-sdk enabled only when DSN set) |
| `ENABLE_API_DOCS` | Optional override; default disabled when `ENVIRONMENT=production` |

Never commit `.env*`, `.vercel/`, backups, or secrets.

## Backups & restore
Use the **unpooled** Neon connection string (not the pooler) for `pg_dump`/`pg_restore`.

```powershell
# from repo root with DATABASE_URL_UNPOOLED loaded into the shell
.\.venv\Scripts\python scripts\db_backup.py backup --db-url "$env:DATABASE_URL_UNPOOLED" --out backups/prod
.\.venv\Scripts\python scripts\db_backup.py verify --file backups\prod\match-YYYYMMDD-HHMMSS.dump
# restore into a CLEAN database/branch only after verifying the backup checksum
.\.venv\Scripts\python scripts\db_backup.py restore --db-url "postgresql://..." --file backups\prod\match-YYYYMMDD-HHMMSS.dump --yes
```

- Take a backup before migrations, bulk imports, or production changes; retain at least 7 daily copies off-site (encrypted bucket / password manager / private repo is not recommended for client data).
- After a restore: open `/ready` (must return `{"status":"ready","database":"ok"}`), sign in, and run **Audit History → Verify audit chain** per organization.
- For local SQLite development the same script copies the DB file and checks `PRAGMA integrity_check`.

## Monitoring & health
- Uptime monitor target: `GET https://match.mbattari.com/ready` (includes DB connectivity) and `GET /health`.
- Optional Sentry: create a project, set `SENTRY_DSN` in Vercel, redeploy. FastAPI/errors are captured automatically; no PII is sent (`send_default_pii=False`).
- Check Vercel deployment/runtime logs and Neon dashboard usage/cold-start latency when investigating incidents.
- Free-tier constraints: Neon Free (1 GB storage, 100 CU-hours/month, scale-to-zero) and Vercel Hobby (non-commercial). **Upgrade Vercel to Pro and Neon to a paid plan before onboarding commercial clients** for capacity, support, and terms.

## User offboarding / incidents
- Admin/owner: **Organization & Users → Edit** to change email/role/password or set Active off; **Delete** deactivates and revokes all sessions immediately (soft delete preserves audit references).
- Passwords: admin can set a new password in Edit (revokes sessions), or user can use **Forgot password?** once SMTP is configured.
- Lost `MATCH_SECRET`: rotate in Vercel env and redeploy; all users must sign in again.
- Finalized runs are immutable; corrections require a new run/adjustment, never DB edits.
- RLS-not-enabled: application-enforced tenant isolation (`org_id`) is covered by tests; never expose the DB directly.

## Operational limits to disclose to clients
- CSV/XLSX only (first worksheet for XLSX; no PDF/OCR/ERP feeds).
- Upload request limit ~4 MB on Vercel; large batches may hit function duration limits.
- No FX conversion; per-currency reconciliation only.
- Data hosting: Vercel Functions (region per project default) + Neon Postgres (`fra1`, EU). Confirm region/data-residency requirements before onboarding EU/Algerian clients.
- Legal: review `docs/legal/*_TEMPLATE.md` with counsel; sign DPA/terms before handling client financial data.
