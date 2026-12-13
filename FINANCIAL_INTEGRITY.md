# FINANCIAL_INTEGRITY.md

Mandatory rules (spec §3) and where they live:

| Rule | Enforcement |
|---|---|
| No binary floats for money | `financial.py` rejects `float` inputs; Decimal end-to-end; NUMERIC(38,10) columns; tests include `type` guards + Hypothesis property tests |
| Canonical economic direction | Positive = money in, negative = money out (business perspective), produced only by an explicit profile sign convention (`SIGNED_AS_PROVIDED`/`CREDIT_POSITIVE`/`DEBIT_POSITIVE`/`ABSOLUTE_WITH_DIRECTION`/`SOURCE_SPECIFIC_MAPPING`); source text/sign/direction + transformation evidence persisted per transaction; fee matching requires same-direction signed equation, refunds require opposite signs (see RECONCILIATION_RULES) |
| Precision contract | `NUMERIC(38,10)`: ≤38 significant / ≤28 integer / ≤10 fractional digits; all arithmetic under `localcontext(prec=50)`; NaN/Infinity/excess digits rejected as domain errors (never 500s, never silent rounding) — see `financial.py` docstring |
| Confirmed only via allocations | `MatchAllocation` rows (UNIQUE per run+transaction) are the sole basis of confirmed totals; legacy CONFIRMED groups without proven allocations count as pending-review after the controlled migration in `app.legacy_migration` |
| Never silently change imported values | Original text preserved (`original_amount_text`, raw `SourceRecord`); unrepresentable amounts rejected, not rounded |
| Never mix currencies | Engine keys every phase by currency; currency-mismatch exceptions; overview reports per-currency totals only |
| Ambiguous ≠ confirmed | Phase logic + tests (`test_ambiguous_candidates_not_confirmed`) |
| Originals immutable | SourceRecord written once at staging; normalization creates separate rows |
| No silent deletes / hidden unmatched | No delete endpoints for financial records; leftovers always become exceptions |
| No invented balancing entries | Residuals reported; adjustments are separate typed, approved records |
| Approval policy backend-enforced | Maker–checker checks in commit/confirm/approve/finalize endpoints |
| No LLM match decisions | Deterministic engine only |
| Provenance & reproducibility | Run snapshots (txn IDs, rule version, currency-metadata version), import checksums, profile versions |
| DB constraints for critical invariants | See DATABASE_DESIGN.md |
| Everything important audited | Hash-chained audit events + verification endpoint/CLI logic |

Rounding: import-time values must already fit the currency scale (no rounding). `quantize_money` (ROUND_HALF_UP) is used only for internal derived totals display, never to alter evidence.
