# TESTING.md

## Run
```
python -m pytest backend/tests -q     # 62 tests (SQLite)
python scripts/pg_verify.py           # 62 tests on REAL PostgreSQL (embedded pgserver, no Docker) + alembic from empty + PG perf (2k pairs)
python scripts/wal_restore_verify.py  # PITR drill: base backup -> post-backup writes -> WAL archive -> crash -> replay -> verify
python scripts/backup_restore_verify.py  # real pg_dump -> restore into clean cluster -> totals/audit/checksum verification
npm run build --prefix frontend       # tsc + vite build
node frontend/browser_smoke.mjs       # Playwright + installed Chromium-family (Brave/Chrome/Edge)
python scripts/e2e_live.py            # 25 LIVE HTTP checks vs running server on :8011 (start.ps1 first)
python scripts/perf.py 5000           # measured engine probe
```

Verified 2026-12-12 on this machine (no Docker): pytest **62 passed on SQLite and 62 passed on real PostgreSQL** (`pg_verify.py`, incl. PG perf 2,000 pairs ≈ 6.0s); **backup→restore VERIFIED** (`backup_restore_verify.py`) and **WAL point-in-time recovery VERIFIED** (`wal_restore_verify.py`: base backup → post-backup seed → WAL switch/archive → immediate stop → restore → replay → 11 transactions recovered, exit 0); frontend build passes; **browser smoke ALL PASSED**; **live E2E 25/25 PASS**. Suites: financial-integrity (exactness, DB currencies, category conservation, reproducibility, durable jobs, concurrent audit) and SSO/MFA/queue (`test_sso_mfa.py`: full OIDC flow vs local fake IdP with real RS256/JWKS verification, TOTP + recovery-code lifecycle, Redis-transport worker execution via fakeredis). See `FINAL_RELEASE_REPORT.md`.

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
- PostgreSQL (embedded probe in `pg_verify.py`): 2,000 exact pairs ≈ **6.0s**
Remaining cost is dominated by per-group ORM flushes. Grouped/partial-heavy workloads are bounded by rule caps and flagged when truncated. Re-measure against your PostgreSQL before sizing production.

## Still not covered
Load/concurrency soak testing and multi-instance behavior (rate limiting and the worker queue are single-node by design — see SECURITY.md). Backup→restore IS executed (`backup_restore_verify.py`); production still needs automated scheduled backups + WAL archiving.
