# TESTING.md

## Run
```
python -m pytest backend/tests -q     # 25 tests
npm run build --prefix frontend       # tsc + vite build
python scripts/perf.py 5000           # measured engine probe
python scripts/e2e_live.py            # 25 LIVE HTTP checks vs running server on :8011 (start.ps1 first)
```

Verified 2026-12-12 on this machine (no Docker): pytest **25 passed**; frontend build passes; **live E2E 25/25 PASS** against the running server (SPA serving at `/`, JSON 404 for unknown `/api/*`, register/login, import+commit, run, reviewer confirm, exception resolve, adjustment self-approval blocked + owner approval, finalize + duplicate guard, export, audit verify). The earlier login "Not Found" was a port collision (another app held :8000); Match now uses :8011 single-origin, and the UI reports unreachable-API explicitly.
Locally the suite runs on isolated SQLite; CI (`.github/workflows/ci.yml`) runs the identical suite against **real PostgreSQL** (`TEST_DATABASE_URL`) after `alembic upgrade head`, plus the frontend build.

## Coverage by area
- **Financial arithmetic** (`test_financial.py`): exact Decimal sums, float rejection, locale separators (1.234,56 vs 1,234.56), currency scales (JPY 0, BHD 3), no-silent-rounding, accounting negatives, Hypothesis quantize property.
- **Import** (`test_import_and_security.py`): valid CSV, invalid-row preservation, duplicate upload 409, European decimal profile, XLSX happy path, formula-cell rejection, zip-bomb/fake-xlsx rejection, export formula escaping.
- **Security/approvals/audit**: cross-tenant isolation, unauthenticated 401, read-only 403, maker–checker import commit + adjustment approval, audit chain intact → tamper detected.
- **Matching** (`test_matching.py`): exact 1:1, fee-adjusted suggested, ambiguous never confirmed, currency mismatch exceptions, 1:N partial, N:1 aggregated, refund/reversal linkage, missing counterpart + date-tolerance discrepancy, rule-version effect (tolerance 3 vs 0 changes outcome on a new run), exception lifecycle + export.
- **E2E** (`test_e2e.py`): org/users → three sources → validate/commit → run → exact + suggested matches → reviewer confirmation → exception resolution → adjustment + approval → finalize (+ duplicate-finalize 409) → export → audit verification. Synthetic data only.

## Measured performance (this machine, local SQLite probe — not a capacity claim)
- 5,000 exact pairs: **7.9s** engine time (was 62s before indexing the rival check; measured again after the fix)
- 20,000 exact pairs: **31.0s**
Remaining cost is dominated by per-group ORM flushes. Grouped/partial-heavy workloads are bounded by rule caps and flagged when truncated. PostgreSQL numbers will differ; re-measure with `scripts/perf.py` against your database before sizing production.

## Not yet verified locally
PostgreSQL-specific behavior (no Docker/`psql` on the authoring machine): the CI job covers it, but treat first production deployment as the real verification. Browser E2E (Playwright) is not included; API-level E2E above covers the full workflow.
