# FINAL_CLOSURE_AUDIT.md — forensic audit for final financial-semantics closure

Date: 2026-12-13 · Method: source inspection + reproduced defects against the running suite. This document describes the state BEFORE this pass's fixes; fixes and evidence are in `FINAL_RELEASE_REPORT.md` Addendum #4.

## State model as found

**Matching/allocation:** Engine phases allocate into in-memory sets; CONFIRMED groups write
`MatchAllocation` rows (added last pass); manual confirmation writes allocations for the
server-validated selection. `recompute_run_totals()` derives confirmed from allocations, but
**falls back to treating every member of a legacy CONFIRMED group (no allocation rows) as
confirmed** — unverified historical groups therefore still influence official totals.

**Direction/sign:** `validate_and_normalize_preview()` derived `direction` purely from the numeric
sign (≥0 credit, <0 debit) for every source. `sign_convention` existed in profile docs/config
examples but was never applied to the amount. Fee matching used
`abs(left) == abs(right) + fees` with **no same-direction check**, so `+100.00` payment matches a
`−97.50` settlement with a 2.50 fee as “fee-adjusted”. Refund/reversal linkage likewise used
absolute-equality only (same-sign “refunds” could link to originals). The confirmation endpoint's
fee branch had the same abs() flaw.

**Worker claiming:** `claim_next_job()` (DB polling) enforced `available_at` + per-org limit via a
read-count-then-CAS sequence (racy: two concurrent claimers can both read count=1 with limit=2 and
both claim → 3 concurrent for one org). `claim_specific_job()` (Redis path) enforced **neither**
`available_at` **nor** the org limit, and the Redis path acked/discarded wake-ups for ineligible
jobs (a future-scheduled job's only wake-up could be lost; an early dequeue could execute early
relative to DB scheduling intent). Fencing generations themselves were verified sound (previous pass).

## Defects

| # | Severity | Defect | Invariant broken | Regression test |
|---|---|---|---|---|
| S1 | CRITICAL | No sign-convention application; direction inferred from sign for all sources | Source-perspective semantics (§2) | `test_sign_conventions.py` |
| S2 | CRITICAL | Fee-adjusted matching via `abs()` accepts opposite-direction records (+100 vs −97.50) | Direction-aware fee equation | signs suite case 2 |
| S3 | HIGH | Refund/reversal linkage by absolute amount only (no inverse-direction requirement) | Inverse economic effect verified | signs suite cases 10–11 |
| S4 | HIGH | Legacy CONFIRMED groups without allocations counted as confirmed via fallback | Only proven allocations count confirmed | `test_legacy_migration.py` |
| S5 | CRITICAL | Redis claim path bypasses `available_at` + org concurrency (second source of truth) | Transport parity; no early execution; quota ceiling | queue parity tests (fakeredis + real Redis) |
| S6 | HIGH | Org concurrency count-then-claim race (no org serialization) | Ceiling ≤ limit under simultaneous claims | concurrent claim test on PostgreSQL |
| S7 | MEDIUM | Redis wake-up acked/discarded when DB job temporarily ineligible (lost wake-up) | No lost wake-ups; delayed requeue required | future-job Redis test |
| S8 | LOW | `sign_convention`/`perspective`/`fee_convention` profile fields undocumented in model; normalization evidence not persisted | Explainable transformation | importer evidence assertions |

## Verified-sound areas (preserved)
Explicit allocation confirmation + exact-balance server validation; Decimal prec-50 contract and
NUMERIC(38,10) bounds; DB-authoritative currency scales; fencing generations + rollback-on-stale;
durable jobs with leases/heartbeat/backoff/dead-letter; hash-chained audit + anchoring; tenant
isolation; maker–checker CAS approvals; backup/WAL-PITR drills; 72-test suite (SQLite + PostgreSQL).

## Target invariants (this pass)
1. Canonical amount = money **in** (+) / **out** (−) to the business, produced only by an explicit
   profile sign convention; original text/sign/direction always preserved in evidence.
2. Matching is direction-aware everywhere: exact signed equality, or same-sign gross = net + fees;
   refunds/reversals require opposite signed economic effect to the original.
3. Confirmed totals derive **only** from `MatchAllocation` rows; legacy confirmations count only
   after deterministic, evidence-backed migration (dry-run capable, idempotent, audited outcomes).
4. One authoritative claim operation for both transports: DB-time eligibility (`available_at`,
   lease expiry), org quota enforced atomically under an org-scoped lock, fencing generation on
   every claim; ineligible Redis wake-ups are delayed-requeued, never ack-discarded or executed early.
