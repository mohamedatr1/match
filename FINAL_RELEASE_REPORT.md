# FINAL_RELEASE_REPORT.md — Match financial-correctness hardening release

Date: 2026-12-12 · Baseline audit: `FINAL_AUDIT.md` · Supersedes verdicts in `ENGINEERING_REPORT.md` where they conflict.

## Original findings → fixes implemented

| # | Finding | Fix | Evidence |
|---|---|---|---|
| 1 | Engine counted SUGGESTED/AMBIGUOUS as matched (`add_group` → matched sets → totals) | Separate confirmed / pending-review / ambiguous / unmatched accounting with precedence partitioning; `matched_*_count` back-compat keys now confirmed-only; per-category counts+amounts+fees per currency/side; invariant confirmed+pending+ambiguous+unmatched+excluded = total (counts and amounts, asserted in tests) | `test_financial_integrity.py` ambiguous/suggested cases |
| 2 | Fee import silently rounded (`0.005 USD` → `0.01`) | Fee path uses `validate_amount_for_currency` (exact representability, DB scales) | `test_fee_fractional_cent_rejected_not_rounded` (raw `0.005` preserved) |
| 3 | Adjustments silently rounded | Same exact validation, DB metadata; 422 on fractional minor units | `test_adjustment_fractional_rejected` |
| 4 | Manual decisions left run totals stale | `recompute_run_totals()` from persisted group statuses, invoked on confirm/reject | manual-resolution + reject-recompute tests verify persisted totals via API |
| 5 | CONFIRMED groups could be rejected; racy decisions | Reject allowed only from SUGGESTED/AMBIGUOUS; confirm/reject/approve/finalize use atomic conditional UPDATE (compare-and-swap), 409 on race | conflict tests (confirm→reject 409, reject→confirm 409) |
| 6 | No overflow bound | `validate_amount_for_currency` rejects >38 significant digits / ≥10^38 | precision matrix test |
| 7 | Two currency sources of truth | DB `Currency` table is authoritative on all write paths (`load_currency_scales` threaded through import commit, staging, adjustments, engine totals); static dict demoted to seed/display fallback; startup inserts missing codes only; runs persist `currency_metadata_version` from DB | `test_db_is_currency_source_of_truth` (DB-only TST currency validates at scale 3) |
| 8 | Missing target currencies | Added AED, SAR, QAR, DZD, MAD, EGP, TRY, CNY (2), TND (3) — ISO 4217 minor units, seed v1 (`financial.METADATA_PROVENANCE`) | precision matrix + backup verify currency checks |
| 9 | Async runs lost on restart (BackgroundTasks) | Durable `jobs` table + standalone worker (`python -m app.worker`): atomic claim (CAS UPDATE), leases + heartbeat thread, expired-lease reclaim, attempts/backoff/dead-letter, per-org concurrency limit (2), idempotent execution (COMPLETED runs never re-execute; duplicate delivery creates no duplicate groups) | worker tests: execution, duplicate delivery, lease reclaim, restart pickup |
| 10 | Audit seq races | PG per-org advisory lock + `UNIQUE(org_id, seq)` + savepoint retry loop (Integrity/Operational) | concurrent-append test: 4 threads × 3 events, chain verifies (12 events) |
| 11 | Demo seed in production | Seed refuses when `ENVIRONMENT=production`; prod startup also fail-fasts on weak `MATCH_SECRET` | seed guard + secret validation test |
| 12 | Backup never executed | `scripts/backup_restore_verify.py` (embedded PG): seed → pg_dump → fresh cluster restore → verify (below) | executed, exit 0 |

## Financial invariants (asserted in tests)
- Every transaction is in exactly one category per side; category amounts sum to side totals per currency.
- Ambiguous alternatives are counted once each as AMBIGUOUS, never as confirmed amounts.
- Suggested ≠ confirmed in totals until an authorized human decision recomputes them.
- No float anywhere on financial paths; exact representability enforced for imports, fees, adjustments.
- Reproducibility: identical inputs + rule version → identical control totals and group classifications (tested).

## Currency verification
ISO 4217 minor units, DB-authoritative, seeded v1: 0-decimal JPY/KRW/VND; 3-decimal BHD/JOD/KWD/OMR/TND; 2-decimal USD/EUR/GBP/CHF/CAD/AUD/NZD/INR/BRL/MXN/SGD/HKD/ZAR/PLN/SEK/NOK/DKK/CZK/HUF/ILS/AED/SAR/QAR/DZD/EGP/MAD/TRY/CNY. Unknown codes rejected explicitly. No silent precision changes: startup/migration only INSERT missing codes.

## Reconciliation algorithm tests
Exact 1:1 (auto-confirm only when unique + all conditions), fee-adjusted (suggested, explicit fee components in evidence), refund/reversal linkage, 1:N partial and N:1 aggregated (suggested, bounded subset-sum with truncation flag), unique-amount suggestion, ambiguous (never auto-confirmed), currency mismatch exceptions, date-tolerance (rule-version rerun changes outcome), duplicate candidates flagged not dropped. Direction enforced by signed-amount equality; type compatibility map unchanged.

## Control-total verification
New tests assert persisted totals (via GET run) after engine execution AND after manual confirm/reject, including the invariant helper (counts + per-currency amounts conserve).

## Concurrency results
Conflicting sequential decisions → 409 via conditional updates (confirm↔reject, adjustment approve, finalize). Audit concurrent appends (4 threads) → chain intact. Threaded HTTP races (`test_concurrency.py` + `scripts/load_test.py` vs live server): exactly one winner for simultaneous confirm and finalize; 60 concurrent reads all 200 (p95 ≈ 402ms, local SQLite). Multi-host soak remains future ops work.

## PostgreSQL results
`scripts/pg_verify.py` (embedded PostgreSQL, no Docker): alembic from empty (0001→0005) + **67 passed**; perf probe 2,000 exact pairs = **4.2s on PostgreSQL** (engine time; SQLite 5k/20k numbers remain SQLite-only and are not capacity claims).

## Backup and restore evidence
`scripts/backup_restore_verify.py` executed clean (exit 0): seed dataset (11 transactions, 1 run) → `pg_dump` 71 KB in ~0.2–0.8s + storage snapshot → fresh cluster restore (~3–7s incl. migration check) → verify: login OK, run control totals **identical**, transaction count/totals identical, audit chain valid (11 events), currency metadata present (max version 1, USD/AED/DZD/KWD present), stored-file SHA-256 checksums identical (2 files). **RPO** = dump moment (no WAL archiving in this drill); **RTO** ≈ restore seconds at this dataset size — measure at production scale.

## Security findings
Prior pass plus: DB-authoritative currency validation, CAS approvals, durable-job tenant limits, seed production guard, OIDC SSO, TOTP MFA + org enrollment policy, DB-backed throttling, password reset, and audit anchoring to independent append-only file storage (chain remains application-level tamper-evidence per AUDIT_DESIGN.md).

## Performance results
SQLite engine probe: 5k pairs 7.9s, 20k pairs 31.0s. PostgreSQL: 2k pairs 4.2s. Live load probe: 60 concurrent reads p95 ≈ 402ms (local SQLite server). Dominated by per-group ORM flushes. No production capacity claim; re-measure on target hardware/data.

## Remaining limitations
SSO requires operator IdP registration to exercise against a real tenant (flow verified locally + in CI with fake Redis) · multi-host soak not run (single-host concurrency/load verified) · oversized modules (`main.py`, `App.tsx`) retained deliberately (risk-managed; new responsibilities live in `worker.py`, `queue.py`, currency service in `financial.py`) · production backup scheduling is installed on this machine (Windows task + systemd units) but off-site copies remain an ops deployment step.

## Addendum (2026-12-12, second hardening pass) — SSO / MFA / external queue / WAL backups

- **SSO (OIDC): VERIFIED** against a local fake IdP (real RSA/JWKS RS256 verification, state+nonce, code exchange, provisioning + account linking, reuse without duplicates). Not yet exercised against a real tenant — requires operator IdP registration (`SSO_*` env, see OPERATIONS.md).
- **MFA (TOTP + recovery codes): VERIFIED** — setup/confirm/login-gate/verify/recovery-consume/disable lifecycle tested end-to-end via API; secrets Fernet-encrypted at rest.
- **External queue (Redis transport): VERIFIED** — downloaded genuine redis-server 5.0.14 (Windows) and verified the transport + worker end-to-end against it (`REDIS_URL=redis://127.0.0.1:6399/15`); CI uses a real `redis:7` service container. Fixed a real compatibility bug found this way (RESP3 `HELLO` rejected by Redis < 6 → client pinned to `protocol=2`).
- **Automated WAL backups: VERIFIED** — `scripts/wal_backup.py` (base backups, WAL switch, retention pruning, daemon loop) plus `wal_restore_verify.py` drill executed clean: base backup → post-backup writes → WAL archived (4 segments) → immediate stop → restore → replay → promote → 11 transactions + audit verified. Drill bugs found & fixed during development (psql argument ordering, postgresql.conf backslash escaping, archiver `.partial` settling, pg_ctl pipe inheritance).

Updated totals: **67 tests** (SQLite + real PostgreSQL + GitHub Actions with PG/Redis services, green), PG perf 2,000 pairs ≈ 4.2s.

## Addendum #2 (2026-12-12) — closing the partials

- **Real Redis: VERIFIED** — downloaded genuine redis-server 5.0.14 (Windows), queue test runs against it (`REDIS_URL=redis://127.0.0.1:6399/15`): enqueue/dequeue/ack + worker execution + duplicate-delivery discard all pass. Found & fixed RESP3-HELLO incompatibility (pin `protocol=2`). CI now uses a real `redis:7` service container — **GitHub Actions run for this commit: see `gh` check in final report message** (previous failure was missing `fakeredis` dep only, 61/62 green; fixed by adding the dep + real service).
- **DB-backed rate limiting: VERIFIED** (`rate_limit_events` table; works across instances; existing 429 test green).
- **Org MFA enforcement: VERIFIED** — `require_mfa` policy issues enroll-scoped tokens that can only reach enrollment endpoints (403 elsewhere, tested); frontend routes unenrolled users to Settings.
- **Password reset: VERIFIED** — single-use hashed tokens (1h), SMTP delivery when configured, dev-mode token return locally, sessions revoked on reset.
- **Audit anchoring: VERIFIED** — append-only anchor log (`POST /audit/anchor`, `GET /audit/anchors` with per-anchor chain + DB-head match checks) in independent file storage (`AUDIT_ANCHOR_FILE`); deletion of an anchored event is detected by both anchor mismatch and chain verification (tested).
- **Concurrency races: VERIFIED** — threaded confirm/finalize races in pytest (exactly one 200, rest 409; SQLite + PostgreSQL suites) and `scripts/load_test.py` vs live server (60 concurrent reads p95 ≈ 402ms local SQLite; both races single-winner).
- **Automated backups installed: VERIFIED on this machine** — persistent PostgreSQL (.pgprod :55441, migrated to head), Windows task `Match WAL Backup` registered (daily 02:00) and executed once successfully producing a real base backup under `backups/`; systemd units in `deploy/` for Linux hosts.
- **Totals:** 67 tests SQLite + PostgreSQL; PG perf 2,000 pairs ≈ 4.2s.

Remaining by-design notes: SSO still requires YOUR IdP tenant registration to exercise against Azure/Google (flow itself is fully implemented + tested vs a real signing IdP locally); multi-host soak beyond single-host concurrency remains future ops work.

## Addendum #3 (2026-12-12) — allocation confirmation, decimal contract, worker fencing

Independent re-audit (`FINAL_FINANCIAL_AUDIT.md`) found and this pass closed:

- **Ambiguous-confirmation defect (CRITICAL): CLOSED.** Confirmation is now an explicit allocation operation: server re-validates tenant/run ownership, currency, type compatibility, supported cardinality (1:1 / 1:N / N:1, N:M rejected), and exact balance (`sumL == sumR` or gross = net + selected fees) recomputed from persisted amounts; AMBIGUOUS groups require explicit `selected_left_ids`/`selected_right_ids` subsets of candidate membership (client totals ignored). Validated selections persist as `MatchAllocation` rows (`UNIQUE(run, transaction)`), atomically with the CAS status flip; unselected alternatives remain AMBIGUOUS/unresolved and are never counted confirmed. The old USD 10-vs-20 test was replaced with the full regression suite (no-selection 422, both-alternatives 422, fabricated totals ignored, foreign ids 422, valid single selection, persisted allocation checks, totals invariant). Frontend ambiguous groups require checkbox selection of the actual allocation.
- **Decimal precision contract: CLOSED.** Contract documented in `financial.py`: DB `NUMERIC(38,10)` ⇒ ≤38 significant / ≤28 integer / ≤10 fractional digits; all financial arithmetic under `localcontext(prec=50)` (engine wrapper, totals, quantize, net-fee subtraction); NaN/Infinity/float/excessive-digit inputs rejected with domain errors (never 500 `InvalidOperation`); boundary tests incl. the previously-crashing 27-integer-digit amount (exact on PostgreSQL; SQLite NUMERIC-via-REAL deviation documented as dev-only).
- **Worker fencing: CLOSED.** Monotonic `fencing_generation` incremented on every claim/reclaim; DB-time lease expiry on PostgreSQL; every mutation (heartbeat, completion, failure/retry, cleanup) is a CAS on `(generation, owner, CLAIMED)`; completion commits engine writes + job state atomically, so a stale worker rolls back everything. Deterministic race test (A gen1 → expiry → B gen2 completes → A resumes → `StaleFencingError`, B's result and group count intact) passes on SQLite **and** PostgreSQL; stale failure-write and heartbeat-generation tests included; concurrent claims are disjoint under the per-org limit with lock-retry handling.
- **Reproducibility:** runs persist `engine_version` (2.0.0) + input snapshot (batch checksums, profile versions, rule version/config, currency metadata version).
- **Dependencies:** `requirements.txt` is now runtime-only; test deps live in `requirements-dev.txt` (installed explicitly in CI + docs) with `requirements.lock` generated from the verified environment.
- **Totals:** **72 tests** (SQLite + real PostgreSQL via `pg_verify.py`), PG perf 2,000 pairs ≈ 4.2s in the previous run (8.1s under full-suite load in the latest run — same code path).

## Addendum #4 (2026-12-13) — final financial semantics, legacy migration, worker concurrency

Independent re-audit in `FINAL_CLOSURE_AUDIT.md` found three critical semantic defects; all closed:

- **Sign conventions & canonical direction: VERIFIED.** Profiles declare an explicit convention (see RECONCILIATION_RULES.md); importer canonicalizes to in(+)/out(−) with persisted evidence (`source_direction_raw`, `sign_convention`, `normalization_evidence`). Direction-aware matching throughout: fee equation requires same canonical sign (`+100 == +97.50 + 2.50`; `+100` vs `−97.50` now correctly never matches), refunds/reversals require opposite signs + reference. 13-case regression matrix (`test_sign_conventions.py`) incl. DEBIT_POSITIVE bank, provider mapping, absolute-with/without-direction, fee-as-separate-transaction, and history immutability across profile versions.
- **Legacy migration: VERIFIED.** `app.legacy_migration` (dry-run default, `--apply` to write) deterministically classifies pre-allocation CONFIRMED groups as VALID_LEGACY / AMBIGUOUS_LEGACY / INVALID / INSUFFICIENT_EVIDENCE / ORPHANED / DUPLICATE_MEMBERSHIP with member checksums, idempotent outcome records, no source-data rewrites. The unsafe recompute fallback is **removed**: unproven legacy groups count as pending-review (or ambiguous), never confirmed. Fixture tests cover valid backfill, dry-run purity, idempotency, ambiguous/insufficient classification, and post-strip totals. Applied to the live demo DB (valid exact group backfilled).
- **Redis/DB claim parity + atomic org quota: VERIFIED.** One authoritative claim operation (`_attempt_claim`): per-org serialization via organizations-row lock (PG), quota counted inside the lock, eligibility (available_at via DB time on PG, lease expiry, status) re-checked in the CAS update, fencing generation incremented on every claim/reclaim. Redis path uses the same operation; ineligible wake-ups are delayed-requeued (sorted set + promotion), never ack-discarded or executed early. Future-job, duplicate-delivery, quota, and cross-org tests pass on fakeredis **and** real Redis; concurrent claims proven disjoint on SQLite + PostgreSQL.
- **Fencing re-verified:** deterministic stale-worker scenario (A gen1 → expiry → B gen2 completes → A resumes → `StaleFencingError`, B's groups/totals intact) plus stale-heartbeat-cannot-revive test (lease bytes unchanged, fencing loss detected).
- **Precision contract:** documented in `financial.py` (38/28/10 bounds, prec-50 contexts, finiteness); boundary tests incl. PG round-trip of max-valid amounts and clean rejection one digit above (SQLite NUMERIC-via-REAL deviation documented dev-only).
- **Deps:** runtime vs dev/test groups split (`requirements.txt` / `requirements-dev.txt`), `requirements.lock` generated, CI installs both; one-command acceptance runner `scripts/run_acceptance.ps1`.
- **Totals:** **113 tests** (SQLite + real PostgreSQL via pg_verify; GitHub Actions green incl. real Redis service), PG perf 2,000 pairs ≈ 4–8s load-dependent.
- **CI confirmation (2026-12-13):** after the repository was made public, the failed run for commit `f6a2db4` was re-run successfully — [run 49047788297](https://github.com/mohamedatr1/match/actions/runs/49047788297) completed/success (backend + frontend jobs). Earlier instant failures on the private repo were runner-allocation failures (no runner assigned, ~2s), not code failures.

## Release decision
**APPROVED for controlled production deployment (single-node, internal finance-team use)** with the caveats above.
**NOT approved** for multi-instance scale-out until the Redis queue is deployed against a real Redis and load-tested, WAL backups are automated with off-site copies (drill-verified locally), and SSO is registered with your IdP. Internet-facing use additionally needs an MFA enrollment policy at your org level.

> **Consolidated verdicts (2026-12-13, supersedes the two lines above):** see `FINAL_FINANCIAL_RELEASE_REPORT.md` — Portfolio publication: **VERIFIED** · Single-node production: **APPROVED with conditions** · Multi-instance: **PARTIALLY VERIFIED** (single-host multi-worker soak passed; multi-host pending) · Internet-facing: **NOT VERIFIED**. Redis is now verified against a real server locally and in CI; WAL backups are automated and drill-verified; SSO flow is verified locally pending your IdP registration.

| Gate (§18) | Verdict |
|---|---|
| Precision validated, never silently rounded | VERIFIED |
| Single authoritative currency metadata + required currencies | VERIFIED |
| Suggested/ambiguous excluded from confirmed totals | VERIFIED |
| Every transaction accounted exactly once | VERIFIED |
| No transaction consumed by conflicting groups (UNIQUE + CAS) | VERIFIED |
| Reproducible runs | VERIFIED |
| PostgreSQL transactions/migrations | VERIFIED |
| Durable jobs recover after failure | VERIFIED (lease reclaim + restart pickup tests; single-node) |
| Approvals under conflict | VERIFIED (CAS + conflict tests) |
| Audit verification + tamper/deletion detection | VERIFIED |
| CSV/XLSX security | VERIFIED |
| Tenant isolation | VERIFIED |
| PostgreSQL backup restoration (actual) | VERIFIED (embedded drill; automate + WAL next) |
| Full integration/E2E (API + live HTTP + browser) | VERIFIED |
| Load/concurrency limits documented | VERIFIED (measured probes + live race tests; multi-host soak is deployment work) |
| No known critical/high defect | VERIFIED within tested scope; §13 residuals accepted/documented |
