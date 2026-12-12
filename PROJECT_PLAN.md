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
| 8 | API + background processing | ⚠️ API done; runs are synchronous/bounded (no worker queue yet — see Known limitations) |
| 9 | Web application | ✅ Done (React/TS, real API data, all 17 areas as sections; Haze-style theme) |
| 10 | Reports, exports, metrics | ✅ Done (overview per-currency totals; formula-safe CSV export; real-data charts) |
| 11 | Security hardening, adversarial + concurrency tests, perf | ⚠️ Adversarial tests done; perf measured (TESTING.md); concurrency mostly via DB constraints + duplicate-finalize guards |
| 12 | E2E verification, backup/restore, final review | ✅ Live HTTP E2E 25/25 PASS (`scripts/e2e_live.py`); ⚠️ backup/restore documented in OPERATIONS.md, Postgres restore rehearsal **not run** (no Docker/Postgres/winget on this machine) |

## Verification evidence (this machine, 2026-12-12)

- `python -m pytest backend/tests -q` → **25 passed** (SQLite; same suite runs on real PostgreSQL in CI via `TEST_DATABASE_URL`)
- `alembic upgrade head` from empty DB → 23 tables created
- `python -m app.seed` → synthetic demo runs end-to-end (6/5/2 rows; residual −9.00 USD explained by fees)
- `npm run build` (frontend) → passes (tsc + vite)
- `python scripts/perf.py 5000` → 7.9s; `20000` → 31.0s (local SQLite engine probe)
- `python scripts/e2e_live.py` vs running server :8011 → **25/25 PASS** (SPA, auth, import, run, approvals, finalize, export, audit)
- Login "Not Found" fixed: root cause was a :8000 port collision with an unrelated app; Match now serves API+UI single-origin on :8011 (`scripts/start.ps1` / `start.bat`), with explicit unreachable-API messaging in the UI.

Honest gaps are listed in the final engineering report (§ Known limitations).
