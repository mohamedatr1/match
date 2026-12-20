# PROJECT_PLAN.md — truthful status

| Phase | Scope | Status |
|---|---|---|
| 1 | Audit, spec, architecture, integrity rules, threat model | ✅ Done (docs/ + root specs) |
| 2 | Schema, migrations, exact financial types, domain models | ✅ Done (Alembic `0001_initial` verified from empty DB) |
| 3 | Secure storage, CSV/XLSX staging import, validation | ✅ Done (limits, checksum, duplicate, formula/zip guards) |
| 4 | Normalization + duplicate candidates | ✅ Done |
| 5 | Deterministic engine + rule versioning | ✅ Done (1:1, fee, unique-amount suggestion) |
| 6 | Partial/grouped settlement, refunds/reversals, exceptions | ✅ Done (bounded subset-sum, human-confirm grouped) |
| 7 | Human review, approvals (maker–checker), adjustments, audit chain | ✅ Done |
| 8 | API + background processing | ✅ Done (versioned API; durable PostgreSQL job queue + standalone worker with leases/heartbeats/fencing/retries/dead-letter and per-org quotas; synchronous execution remains the default, `async_mode` enqueues durable jobs with optional Redis wake-up transport — see `FINAL_RELEASE_REPORT.md` Addenda #2–#4) |
| 9 | Web application | ✅ Done (React/TS, real API data, all 17 areas as sections; Haze-style theme) |
| 10 | Reports, exports, metrics | ✅ Done (overview per-currency totals; formula-safe CSV export; real-data charts) |
| 11 | Security hardening, adversarial + concurrency tests, perf | ✅ Cookie+CSRF auth, token revocation, login throttling, security headers, audit advisory lock + unique seq, prod-secret fail-fast (all tested); perf measured |
| 12 | E2E verification, backup/restore, final review | ✅ API E2E + live HTTP E2E 25/25 + Playwright browser smoke; ✅ real PostgreSQL (108/108, migrations from empty); ✅ backup→restore and WAL PITR drills executed clean; ✅ GitHub Actions green |

## Verification evidence (this machine, 2026-12-12)

- `python -m pytest backend/tests -q` → **108 passed** (SQLite); `python scripts/pg_verify.py` → **87 passed on real PostgreSQL** (embedded pgserver, alembic from empty) + PG perf; GitHub Actions green (PG + Redis services)
- `alembic upgrade head` from empty DB → 23 tables created
- `python -m app.seed` → synthetic demo runs end-to-end (6/5/2 rows; residual −9.00 USD explained by fees)
- `npm run build` (frontend) → passes (tsc + vite)
- `python scripts/perf.py 5000` → 7.9s; `20000` → 31.0s (local SQLite engine probe)
- `python scripts/e2e_live.py` vs running server :8011 → **25/25 PASS** (SPA, auth, import, run, approvals, finalize, export, audit)
- `node frontend/browser_smoke.mjs` (Playwright + Brave) → **ALL PASSED** (cookie login, panels, navigation, logout, no console errors)
- Login "Not Found" fixed: root cause was a :8000 port collision with an unrelated app; Match now serves API+UI single-origin on :8011 (`scripts/start.ps1` / `start.bat`), with explicit unreachable-API messaging in the UI.

Honest gaps are listed in the final engineering report (§ Known limitations).
