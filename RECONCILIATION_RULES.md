# RECONCILIATION_RULES.md

Deterministic phases (same inputs + same rule version ⇒ same result; inputs/outputs are processed in stable sorted order). No LLM is involved in any match decision.

1. **Exact 1:1 (auto-confirm eligible):** same currency, normalized reference equal (trim, or trim+case per rule), signed amount exactly equal, compatible types, dates within tolerance, and the pairing is unique on both sides. Only this phase may auto-confirm, and only when `auto_confirm_exact` is on.
2. **Fee-adjusted (suggested):** signed equation with **same canonical direction**: `gross == net + explicit fees` in magnitude, both sides same sign (e.g. `+100.00 == +97.50 + 2.50`). Opposite-direction records can never fee-match — `abs()` alone is not sufficient. Fees stay explicit fields/records (included exactly once); evidence persists the exact equation, both directions, and fee components. Requires human confirmation (explicit allocation).
3. **Refund/reversal/chargeback linkage (suggested):** validated `related_reference` + equal magnitude + **opposite canonical signs** (original payment ↔ refund/reversal inverse economic effect) + same currency. Same-sign “refunds” never link.
4. **Grouped settlement (suggested):** 1:N and N:1 exact subset-sums, bounded (`max_group_size` default 4, candidate cap 50, search limit 20,000). If the search bound is exceeded the run is flagged `candidate_search_truncated` — never silently partial. Multiple distinct subsets ⇒ ambiguous exception.
5. **Unique amount-only (suggested):** sole candidate by amount+currency+date; reference differs. Never auto-confirmed.
6. **Ambiguity:** multiple exact candidates or rival claims ⇒ `AMBIGUOUS` group + high-severity exception; human must resolve.
7. **Leftovers:** every unmatched transaction becomes an exception (UNMATCHED_LEFT/RIGHT, DUPLICATE_CANDIDATE, CURRENCY_MISMATCH, FEE/AMOUNT_DISCREPANCY, DATE_DISCREPANCY hints). Nothing is hidden or auto-balanced; residuals per currency are reported exactly.

## Control totals (accounting categories)
Allocation during phase execution is separate from accounting classification. Every transaction is in exactly one category per side, by precedence **confirmed > pending-review (suggested, reserved) > ambiguous (reserved candidates, never counted as matched) > unmatched** (excluded-with-reason is an explicit zero category today). Control totals report counts, amounts, and fees **per category, per side, per currency**, and categories sum exactly to side totals. `matched_*_count` keys mean **confirmed only**. Manual confirm/reject decisions recompute persisted run totals from group statuses (`recompute_run_totals`), so totals never claim a suggested match is confirmed.

Currency rule: different currencies are never matched. FX requires explicit rate source/timestamp/policy (not implemented — by design, no silent inference).

## Import profiles for real invoice/facture files
Profiles are versioned and declare everything explicitly: `column_mapping` (external_reference, amount, transaction_date required; currency required unless `default_currency` is set; optional transaction_type, fee_amount, related_reference, direction), `date_format` (strftime, e.g. `%d/%m/%Y`), `decimal_separator`, `thousands_separator`, `sign_convention` (+ optional `direction_field` / `source_sign_mapping`), `csv_delimiter` (`,` `;` tab `|`), `encoding` (`utf-8` default, `cp1252`, `latin-1`), `default_currency`, and `required_columns`. Type aliases normalize invoice vocabulary: `invoice`/`facture`/`paiement`/`facture_client` → `payment`, `avoir`/`credit_note`/`remboursement` → `refund` (canonical direction still comes from the sign convention, never from the word). Type compatibility includes `payment` ↔ `bank_credit` / `bank_debit` so invoice files reconcile against bank statement lines; signed amounts still enforce direction. Unsupported delimiters/encodings/currencies are rejected explicitly, never guessed.

## Canonical direction & sign conventions (import profiles)
Canonical signed amount: **positive = money in to the business (economic credit), negative = money out (economic debit)** — regardless of how the source system formats its numbers. Each `ImportProfile` must declare how its source is interpreted; the importer applies exactly one explicit policy and persists evidence (`source_direction_raw`, `sign_convention`, `normalization_evidence` with source/canonical amounts and perspective):

- `SIGNED_AS_PROVIDED` (default): source sign already uses business perspective; canonical = source.
- `CREDIT_POSITIVE`: source + = credit/in, − = debit/out; canonical = source.
- `DEBIT_POSITIVE`: source + = debit/out, − = credit/in; canonical = −source.
- `ABSOLUTE_WITH_DIRECTION`: source amount is absolute; requires `direction_field` (or a `direction` column mapping) with credit/debit word values; missing/unrecognized direction → row rejected for review, never guessed.
- `SOURCE_SPECIFIC_MAPPING`: `source_sign_mapping {transaction_type: ±1}` multipliers; unmapped types are rejected.

Unknown conventions / incomplete mappings are rejected at profile creation. Changing a profile (new version) never changes already-imported records. Matching verifies currency, type compatibility, canonical direction (signed equality, same-sign fee equation, opposite-sign refund linkage), references, dates, and existing allocations — never `abs()` alone.

## Manual confirmation = explicit allocation
Confirming a group requires a validated allocation set: AMBIGUOUS groups require explicit `selected_left_ids`/`selected_right_ids` (subsets of candidate membership, supported cardinality 1:1/1:N/N:1, exact balance recomputed server-side from persisted amounts, fees explicit). Unselected alternatives remain AMBIGUOUS/unresolved. Confirmed allocations persist as `MatchAllocation` rows (`UNIQUE(run, transaction)`); control totals derive confirmed counts **only** from allocations (legacy CONFIRMED groups without allocations count as pending-review until the controlled legacy migration in `app.legacy_migration` proves them).

Reference normalization is rule-configured (`trim` default; `trim_case` uppercases). Meaningful identifier characters are never stripped.
