# Match — Final Engineering Report

## 1. Implemented capabilities
Versioned import profiles; secure CSV/XLSX staging (checksum, duplicate-upload rejection, row validation with preserved invalid rows, XLSX formula/zip guards); commit-only normalization with original-text preservation; deterministic reconciliation (exact 1:1, fee-adjusted, refund/reversal/chargeback linkage, bounded 1:N and N:1 grouped settlement, unique-amount suggestions, ambiguity surfacing); per-currency control totals and residuals; exception lifecycle (assign/resolve/reopen + comments); typed adjustments; backend maker–checker approvals; run finalization gates; formula-safe CSV export; per-currency overview metrics; hash-chained audit with verification; role-based auth (passwords + hashed API keys); full operational SPA over the real API; Alembic migrations; Docker Compose (Postgres); CI (Postgres integration + frontend build).

## 2. Architecture
Modular monolith: FastAPI (`backend/app/main.py`, `importer.py`, `engine.py`, `audit.py`, `security.py`, `financial.py`) + PostgreSQL + filesystem evidence storage; React/TypeScript/Vite frontend. See `ARCHITECTURE.md`.

## 3. Financial data model
Organizations/users/roles, accounts, data sources, import profiles/batches, immutable source records, normalized transactions (signed Decimal amount, currency, fee, net, references, original text), versioned rules, runs with input snapshots, match groups/members/candidates/decisions, exceptions, adjustments, approvals, comments, audit events, exports. DB constraints: UNIQUE(org,checksum), UNIQUE(source_record), UNIQUE(run,transaction) membership, FKs, status/fee/direction CHECKs. See `DATABASE_DESIGN.md`.

## 4. Matching algorithms
See `RECONCILIATION_RULES.md` (five phases, bounded grouped subset-sum with truncation flag, ambiguity ⇒ exception, never auto-balanced).

## 5. Currency & rounding policies
ISO-4217 minor units (JPY/KRW/VND 0; USD/EUR… 2; BHD/JOD/KWD/OMR 3) via versioned `Currency` metadata + `financial.py`. Imports must be exactly representable — rejection instead of rounding. No floats anywhere (rejected at parse boundaries). Cross-currency matching impossible by construction.

## 6. Import validation results
CSV/XLSX happy paths, European separators, invalid-row preservation with reasons, duplicate candidates flagged (not dropped), formula cells rejected, zip-bomb guards — all covered by automated tests (§8).

## 7. Financial correctness tests
`test_financial.py` (exactness, scales, locales, Hypothesis property) + `test_matching.py` (spec §19B fixtures 1–18 substantially: exact, 1:N, N:1, fee, missing, duplicate/ambiguous, repeated amounts, refund, reversal, chargeback linkage code path, currency mismatch, date tolerance before/after, rule-version change).

## 8. Security assessment
See `SECURITY.md`/`THREAT_MODEL.md`. Adversarial tests cover cross-tenant access, unauthenticated/read-only denial, self-approval, malicious files, export injection, audit tampering.

## 9. Approval & audit verification
Maker–checker enforced server-side for import commit, match confirm, adjustment approve, finalize (owner/admin bootstrap exemption documented). Audit chain verifies intact and detects a mutated row (tested).

## 10. Performance results (measured, local SQLite probe)
5k exact pairs ≈ 7.9s; 20k ≈ 31.0s engine time (`scripts/perf.py`). Dominated by per-group ORM flushes. Not a production capacity claim; re-measure on target Postgres.

## 11. E2E evidence
`test_e2e.py`: full spec §19F flow with synthetic data, including reviewer confirmation, adjustment approval by a second user, finalization guards, export, and audit verification — passing. Additionally **`scripts/e2e_live.py` against the real running server (:8011): 25/25 PASS** (SPA serving, JSON-404 routing, auth incl. bad-password rejection, import/commit, run, confirm, resolve, adjustment approval + self-approval block, finalize + duplicate guard, export, audit). Login "Not Found" bug fixed: root cause was an unrelated app holding :8000; Match now runs single-origin on :8011 via `scripts/start.ps1`.

## 12. Backup & restore results
**NOT VERIFIED on this machine** (no Docker/PostgreSQL available during authoring). Procedures documented in `OPERATIONS.md`; CI proves schema creation on real PostgreSQL. Rehearse restore before production.

## 13. Known limitations
Synchronous (non-queued) reconciliation/import processing; no Playwright browser E2E; grouped-search rival heuristics for fee phase; audit chain is app-level tamper evidence (not external anchoring); Postgres runtime behavior verified via CI configuration but not executed locally; XLSX numeric cells read via `repr` text (formula cells rejected); no SSO/WAF/rate-limit middleware (edge proxy responsibility); FX matching intentionally absent.

## 14. Requirement verdicts
| Requirement | Verdict |
|---|---|
| Clean install (native, no Docker) | VERIFIED (`start.ps1`: venv check → alembic from empty → seed → serve :8011; live E2E green) |
| Docker Compose path | PARTIALLY VERIFIED (compose defined; Docker unavailable on this machine) |
| Migrations from empty DB | VERIFIED (SQLite locally, 23 tables; Postgres in CI config) |
| AuthN/AuthZ + tenant isolation | VERIFIED (tests) |
| CSV/XLSX import + validation + originals preserved | VERIFIED |
| Exact Decimal arithmetic + currency rules | VERIFIED |
| Duplicate handling | VERIFIED (upload 409; record candidates flagged) |
| 1:1 / partial / grouped / fees / refunds / reversals | VERIFIED (engine tests) |
| Ambiguous never auto-confirmed | VERIFIED |
| Rule versioning + reproducible runs | VERIFIED |
| Exceptions lifecycle | VERIFIED |
| Backend approval policy | VERIFIED |
| Audit + verification | VERIFIED (within documented threat model) |
| Export security | VERIFIED |
| API + web app on real data | VERIFIED (API tests; frontend build; live HTTP E2E incl. SPA serving on :8011; still no Playwright browser E2E) |
| Concurrency (duplicate finalize/commit) | PARTIALLY VERIFIED (guards + tests; no load/concurrency harness) |
| Backup restoration | NOT VERIFIED locally (documented; rehearse in target env) |
| CI passes | PARTIALLY VERIFIED (workflow defined; not executed on GitHub from here) |
| No regulatory claim | VERIFIED (none made) |

## Exact commands & results (authoring machine)
- `.\.venv\Scripts\python -m pytest backend\tests -q` → **25 passed**
- `cd backend; alembic upgrade head` (empty SQLite) → 23 tables
- `python -m app.seed` → demo imports committed; run residual −9.00 USD with fees explained
- `npm run build --prefix frontend` → success
- `python scripts/perf.py 5000` → 7.893s · `20000` → 30.953s
- `python scripts/e2e_live.py` (server on :8011) → **25/25 PASS**; demo login `demo@match.local` verified live

Vercel CLI note: not installed on this machine and not required — deployment target here is Docker Compose/PostgreSQL (`npm i -g vercel` only if you later choose Vercel hosting).
