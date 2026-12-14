# FINAL_AUDIT.md — independent financial/engineering audit (pre-hardening state)

Date: 2026-12-12 · Method: source inspection of backend/frontend/tests/docs + executed test suites.
Severity: **C**ritical / **H**igh / **M**edium / **L**ow.

## Confirmed financial defects

1. **[C] Engine conflates allocation with confirmation.** `engine.add_group()` adds every group's
   transactions to `matched_left/matched_right` regardless of CONFIRMED/SUGGESTED/AMBIGUOUS, and
   `_control_totals()` reports those sets as "matched". Suggested and ambiguous records therefore
   appear matched in control totals (double-counting risk: an ambiguous group with 1 left + N rights
   counts all N rights as matched). Fix: separate confirmed / pending-review / ambiguous / unmatched
   accounting with exact-one-category invariant (see FINAL_RELEASE_REPORT.md).
2. **[C] Silent rounding of fees.** Importer fee path calls `quantize_money(fee, currency)`
   (ROUND_HALF_UP) without representability check — `0.005 USD` fee would silently become `0.01`.
   Amount path correctly rejects; fee path did not.
3. **[C] Silent rounding of adjustments.** `POST /adjustments` quantizes submitted amount with
   ROUND_HALF_UP instead of rejecting fractional minor units.
4. **[H] Manual decision totals go stale.** Confirming/rejecting a suggested group did not update the
   run's persisted control totals, so snapshots diverge from persisted group states.
5. **[H] Confirmed matches can be flipped.** `reject_match` accepted CONFIRMED groups (no state guard),
   allowing confirm→reject reversal without an explicit reopening-like audited path; no conditional
   (compare-and-swap) updates against concurrent confirm/reject/finalize races.
6. **[M] No overflow bound.** Amounts with >38 significant digits relied on DB errors (500s) instead of
   clean 422 validation.

## Currency metadata

7. **[H] Two sources of truth.** `Currency` DB table existed but all scale logic used the static
   `CURRENCY_MINOR_UNITS` dict in `financial.py`; DB could drift silently. Runs stored a hard-coded
   metadata version (1).
8. **[M] Missing target-market currencies.** DZD, AED, SAR, QAR (and MAD/TND/EGP/TRY/CNY) unsupported →
   imports in those currencies rejected as "unknown" despite valid ISO codes.

## Algorithmic / engine

9. **[M] Ambiguous rights are consumed silently** (see #1): they vanish from unmatched exceptions
   without an explicit AMBIGUOUS accounting category (the AMBIGUOUS_MATCH exception exists, but totals hid them).
10. **[L] Fee-adjusted phase sums left+right fees** — defensible only because evidence records both
    components; documented explicitly in evidence payload. Kept, documented.
11. Candidate/group search limits exist and truncation is flagged — verified OK. Direction is enforced
    via signed-amount equality; type compatibility map verified OK.

## Persistence / background processing

12. **[H] (RESOLVED in Addendum #2) `async_mode` used in-process BackgroundTasks** — a process restart loses queued runs; no
    durable job record, lease, retry, or dead-letter. No standalone worker command.
13. **[M] Audit seq generation** relied on max+1 with a Postgres advisory lock but no DB uniqueness on
    `(org_id, seq)`; SQLite concurrent writers could collide without retry.

## Security

14. **[M] Demo seed credentials** could be created in production (seed had no environment guard).
15. Verified OK: tenant scoping, maker–checker, cookie+CSRF, token revocation, login throttling,
    upload guards (zip/formula/size), export escaping, XLSX never executes formulas/macros.

## Recovery / performance

16. **[H] Backup/restore never executed** — only documented. (Now feasible: embedded PostgreSQL ships
    `pg_dump`/`psql`; see backup script.)
17. **[M] Benchmarks were SQLite-only** and must not be presented as PostgreSQL capacity.
18. **[L] `main.py`/`App.tsx` are oversized** — accepted with rationale (see FINAL_RELEASE_REPORT §13 note);
    jobs/currency/audit are separate modules. Splitting routers mid-hardening was judged higher-risk than valuable.

## Documentation inconsistencies found

19. TESTING/ENGINEERING_REPORT claimed PostgreSQL only via CI config; embedded-PG verification now supersedes.
20. RECONCILIATION_RULES described matched totals without distinguishing confirmed vs suggested (now corrected).
21. No LICENSE file; no CHANGELOG; demo-credential production guard absent from OPERATIONS.

## What was already sound (preserved)
Exact-Decimal import validation for amounts, original-evidence preservation, duplicate-upload DB
uniqueness, versioned rules with run snapshots, maker–checker enforcement, hash-chained audit with
tamper detection, tenant isolation tests, formula-safe exports.
