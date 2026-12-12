# FINAL_FINANCIAL_AUDIT.md — forensic audit before final hardening

Date: 2026-12-12 · Scope: engine, financial arithmetic, importer, confirm/approve endpoints,
worker/jobs, audit, currency service, tests, deployment, docs. Method: source inspection + executed suites.

## Current state model (as found)

**Engine allocation during execution:** `matched_left/matched_right` sets in `run_reconciliation`
are *allocation* sets (prevent reuse in later phases). Accounting categories (confirmed/pending/
ambiguous) were added in the previous hardening pass and control totals partition by them with
precedence confirmed > pending > ambiguous > unmatched. **But confirmed classification was derived
purely from group *status***: `recompute_run_totals` treated every member of a CONFIRMED group as
confirmed-allocated, and the confirm endpoint flipped status without validating any allocation.

**Defect A1 [CRITICAL] — Ambiguous confirmation consumes all alternatives.**
An AMBIGUOUS group (1 left × N right candidates, each USD 10.00) could be confirmed wholesale via
`POST /matches/{id}/confirm` with no selection, no subset validation, and no exact-balance check on
the *selected* set. Recompute then counted USD 20.00 of settlements as confirmed against USD 10.00
source. The existing test `test_ambiguous_manual_resolution_updates_totals` explicitly asserted this
invalid outcome (confirmed_left=1, confirmed_right=2). Confirmation must become an explicit,
server-validated allocation (see FINAL_RELEASE_REPORT addendum): subset of members, supported
cardinality (1:1 / 1:N / N:1), single currency, compatible types, exact sum or explicit
gross = net + fees arithmetic recomputed from persisted amounts, no pre-existing allocation,
atomic persistence of allocation rows distinct from candidate membership.

**Defect A2 [HIGH] — No allocation records.** `MatchGroupMember` conflates “was a candidate” with
“was consumed”. There was no DB-level guarantee that a transaction is confirmed in at most one
group (only engine-phase allocation sets, bypassable via manual confirmation of overlapping groups).

## Decimal precision state model (as found)

- DB columns: `NUMERIC(38,10)` (38 significant digits, scale 10, ≤28 integer digits).
- Python default Decimal context: precision **28** — `quantize()` of a 30-digit valid amount
  (`999999999999999999999999999.99`, 29 sig digits) raises `InvalidOperation` (500), while
  `MAX_SIGNIFICANT_DIGITS=38` promised 38. Engine/importer sums also evaluated under prec-28
  context, silently rounding large totals.
- Validation existed (`validate_amount_for_currency`, overflow digit count) but was not aligned
  to an explicit contract (integer-digit bound derived from NUMERIC(38,10) was implicit), and
  NaN/Infinity Decimal inputs were not explicitly rejected at the validate boundary.
- Fix direction: documented contract (38 total / ≤28 integer / ≤10 fractional storage; currency
  scale ≤3 by metadata), `localcontext` prec=50 for quantize/sums, integer-digit + finiteness +
  capacity checks returning domain errors (never 500s), boundary tests incl. DB round-trips on PG.

## Worker fencing state model (as found)

Jobs had leases + attempts + CAS claiming by status, but **no fencing generation**: a worker whose
lease expired and whose job was reclaimed could still complete/fail/heartbeat the job it no longer
owned, overwriting the new owner's state (completion writes were not generation-checked; heartbeat
updated by id+worker only, still able to extend a lease after reclaim if worker id matched strings
were stale-read). Engine writes and job completion committed together, but without a generation
check a stale worker could commit its (rolled-back-never) result over the new owner's.
Fix direction: monotonic `fencing_generation` incremented on every successful claim (including
reclaim), DB-time lease checks, and every mutation (heartbeat, completion, failure/retry,
cleanup) conditioned on `(id, fencing_generation, claimed_by, status=CLAIMED)` with rollback of
the whole execution transaction when the CAS loses.

## Other observations (preserved / previously verified)
- Currency metadata is DB-authoritative on write paths; seed dict is bootstrap/display only. Runs
  record `currency_metadata_version` but not engine version or an input snapshot — added in this pass.
- Test deps: `fakeredis` had been added to runtime requirements to make CI pass; proper fix is a
  dev/test dependency group (`requirements.txt` = runtime, `requirements-dev.txt` = test) installed
  explicitly in CI/docs, with a pinned lockfile (`requirements.lock`) for reproducibility.
- Audit: advisory lock (PG) + UNIQUE(org,seq) + retry loop verified; anchoring implemented.
- Approvals: CAS conditional updates + maker–checker verified previously; concurrent HTTP races
  now covered by threaded tests + live load probe.

## Accounting invariants (target model, enforced by tests)
1. Every eligible transaction: exactly one of confirmed / pending / ambiguous / unmatched / excluded, per side.
2. Confirmed ⇒ exactly one allocation row (DB UNIQUE(run, transaction)); allocations only from validated selections or engine-exact groups.
3. Category amounts per currency sum to side totals; no currency mixing; candidate alternatives never contribute confirmed amounts.
4. Manual confirmation changes totals only through validated allocations, exactly once (CAS on group status + allocation uniqueness).
5. Stale worker (old fencing generation) can mutate nothing: every write is generation-checked, execution rolls back on fencing loss.
6. Monetary values never silently round: inputs validated to currency scale + DB capacity; arithmetic under explicit prec-50 context.
