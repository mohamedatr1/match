# TESTING.md

## Run
```
python -m pytest backend/tests -q     # 33 tests (SQLite)
python scripts/pg_verify.py           # 33 tests on REAL PostgreSQL (embedded pgserver, no Docker) + alembic from empty
npm run build --prefix frontend       # tsc + vite build
node frontend/browser_smoke.mjs       # Playwright + installed Chromium-family (Brave/Chrome/Edge)
python scripts/e2e_live.py            # 25 LIVE HTTP checks vs running server on :8011 (start.ps1 first)
python scripts/perf.py 5000           # measured engine probe
```

Verified 2026-12-12 on this machine (no Docker): pytest **33 passed on SQLite and 33 passed on real PostgreSQL** (`pg_verify.py`); frontend build passes; **browser smoke ALL PASSED** (cookie login → Overview panels → sections → logout, zero console errors; screenshot `docs/overview-browser.png`); **live E2E 25/25 PASS**. The earlier login "Not Found" was a port collision (another app held :8000); Match uses :8011 single-origin and reports unreachable-API explicitly.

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
Remaining cost is dominated by per-group ORM flushes. Grouped/partial-heavy workloads are bounded by rule caps and flagged when truncated. Re-measure against your PostgreSQL before sizing production.

## Still not covered
Load/concurrency soak testing, multi-instance behavior (rate limiting and async execution are single-node by design — see SECURITY.md), and backup→restore rehearsal (procedure in OPERATIONS.md; not executed on this machine).
