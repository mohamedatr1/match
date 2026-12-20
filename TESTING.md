# TESTING.md

## Run
```
python -m pytest backend/tests -q     # 108 tests (SQLite)
python scripts/pg_verify.py           # 108 tests on REAL PostgreSQL (embedded pgserver, no Docker) + alembic from empty + PG perf (2k pairs)
python scripts/load_test.py           # concurrent reads + confirm/finalize race invariants vs live server
python scripts/wal_restore_verify.py  # PITR drill: base backup -> post-backup writes -> WAL archive -> crash -> replay -> verify
python scripts/backup_restore_verify.py  # real pg_dump -> restore into clean cluster -> totals/audit/checksum verification
npm run build --prefix frontend       # tsc + vite build
node frontend/browser_smoke.mjs       # Playwright + installed Chromium-family (Brave/Chrome/Edge)
python scripts/e2e_live.py            # 25 LIVE HTTP checks vs running server on :8011 (start.ps1 first)
python scripts/perf.py 5000           # measured engine probe
```

Verified 2026-12-12 on this machine (no Docker): pytest **108 passed on SQLite and 108 passed on real PostgreSQL** (`pg_verify.py`, incl. PG perf 2,000 pairs ≈ 4.2s); **backup→restore VERIFIED**; **WAL PITR VERIFIED** (exit 0, 11 transactions recovered via replay); **real Redis VERIFIED** (redis-server 5.0.14 on :6399 — queue test with `REDIS_URL=redis://127.0.0.1:6399/15`; CI uses a real `redis:7` service); **load test PASSED** (60 concurrent reads p95 ≈ 402ms local SQLite; confirm/finalize races exactly-one-winner); frontend build passes; **browser smoke ALL PASSED**; **live E2E 25/25 PASS**. Suites: financial-integrity, hardening, SSO/MFA/queue (`test_sso_mfa.py` incl. enrollment policy, password reset, audit anchoring), concurrency (`test_concurrency.py`). See `FINAL_RELEASE_REPORT.md`.

## Coverage by area
- **Financial arithmetic** (`test_financial.py`): exact Decimal sums, float rejection, locale separators (1.234,56 vs 1,234.56), currency scales (JPY 0, BHD 3), no-silent-rounding, accounting negatives, Hypothesis quantize property, currency-total formatting regression (`1241.5000000000` bug).
- **Import** (`test_import_and_security.py`): valid CSV, invalid-row preservation, duplicate upload 409, European decimal profile, XLSX happy path, formula-cell rejection, zip-bomb/fake-xlsx rejection, export formula escaping.
- **Security/approvals/audit**: cross-tenant isolation, unauthenticated 401, read-only 403, maker–checker, audit tamper detection.
- **Hardening** (`test_hardening.py`): security headers + X-Request-ID, production-secret fail-fast, login throttling (429 after 5 failures), cookie session + CSRF (403 without, 201 with), change-password revokes old tokens, metrics authorization, async run completion.
- **Matching** (`test_matching.py`): exact 1:1, fee-adjusted suggested, ambiguous never confirmed, currency mismatch, 1:N partial, N:1 aggregated, refund/reversal linkage, missing counterpart + date discrepancy, rule-version effect, exception lifecycle + export.
- **E2E**: `test_e2e.py` (API-level §19F flow), `scripts/e2e_live.py` (25 checks vs running server), `frontend/browser_smoke.mjs` (real browser).

## Measured performance (this machine, local SQLite probe — not a capacity claim)
- 5,000 exact pairs: **7.9s** engine time (was 62s before indexing the rival check)
- 20,000 exact pairs: **31.0s**
- PostgreSQL (embedded probe in `pg_verify.py`): 2,000 exact pairs ≈ **4–10s** (load-dependent)
- Live load probe (`scripts/load_test.py`, local SQLite server): 60 concurrent reads, p50 ≈ 325ms / p95 ≈ 402ms — local dev numbers only, not production capacity.
Remaining cost is dominated by per-group ORM flushes. Grouped/partial-heavy workloads are bounded by rule caps and flagged when truncated. Re-measure against your PostgreSQL before sizing production.

## Still not covered
Long-duration soak testing and multi-host scale-out verification (rate limiting is DB-backed and workers claim atomically, so multi-instance is designed-for; a multi-host soak remains future work). Backups: scheduled task registered on this machine (`Match WAL Backup`, daily 02:00, executed successfully) + systemd units in `deploy/`; production still needs off-site copies.
