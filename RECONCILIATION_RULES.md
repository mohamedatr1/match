# RECONCILIATION_RULES.md

Deterministic phases (same inputs + same rule version ⇒ same result; inputs/outputs are processed in stable sorted order). No LLM is involved in any match decision.

1. **Exact 1:1 (auto-confirm eligible):** same currency, normalized reference equal (trim, or trim+case per rule), signed amount exactly equal, compatible types, dates within tolerance, and the pairing is unique on both sides. Only this phase may auto-confirm, and only when `auto_confirm_exact` is on.
2. **Fee-adjusted (suggested):** |gross| == |net| + fees exactly (fees stay explicit records/fields; originals untouched). Requires human confirmation.
3. **Refund/reversal/chargeback linkage (suggested):** validated `related_reference` + equal absolute amount + same currency.
4. **Grouped settlement (suggested):** 1:N and N:1 exact subset-sums, bounded (`max_group_size` default 4, candidate cap 50, search limit 20,000). If the search bound is exceeded the run is flagged `candidate_search_truncated` — never silently partial. Multiple distinct subsets ⇒ ambiguous exception.
5. **Unique amount-only (suggested):** sole candidate by amount+currency+date; reference differs. Never auto-confirmed.
6. **Ambiguity:** multiple exact candidates or rival claims ⇒ `AMBIGUOUS` group + high-severity exception; human must resolve.
7. **Leftovers:** every unmatched transaction becomes an exception (UNMATCHED_LEFT/RIGHT, DUPLICATE_CANDIDATE, CURRENCY_MISMATCH, FEE/AMOUNT_DISCREPANCY, DATE_DISCREPANCY hints). Nothing is hidden or auto-balanced; residuals per currency are reported exactly.

Currency rule: different currencies are never matched. FX requires explicit rate source/timestamp/policy (not implemented — by design, no silent inference).

Reference normalization is rule-configured (`trim` default; `trim_case` uppercases). Meaningful identifier characters are never stripped.
