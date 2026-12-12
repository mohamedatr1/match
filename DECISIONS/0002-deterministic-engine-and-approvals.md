# ADR 0002 — Deterministic matching; ambiguity surfaced; maker–checker

- **Context:** Financial matches must be explainable and reproducible; ambiguous candidates must never be guessed (spec §3, §7, §11).
- **Decision:** Phased deterministic engine (exact → fee-adjusted → refund/reversal linkage → bounded grouped → unique-amount suggestion). Only unique exact 1:1 may auto-confirm. Grouped/partial/suggested/ambiguous require human decision. Organization policy enforces separation of duties on the backend for import commit, match confirmation, adjustment approval, and run finalization.
- **Consequences:** Operators see evidence for every group; some matches wait for reviewers by design; rule changes create new versions/runs instead of rewriting history.
