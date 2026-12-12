# PRODUCT_SPEC.md

## Users
E-commerce/payment-ops/finance teams reconciling internal orders vs payment-provider settlements vs bank statements.

## Core workflow
1. Configure financial accounts + versioned import profiles (column mapping, date format, decimal/thousands separators).
2. Upload CSV/XLSX → checksum, secure storage, staged rows with validation errors and duplicate candidates.
3. A second operator commits valid rows (maker–checker when policy on); invalid rows are preserved, never imported.
4. Create/version reconciliation rules; run deterministic reconciliation between committed batches.
5. Review match groups with evidence (exact, fee-adjusted, refund/reversal-linked, grouped/partial, ambiguous), confirm/reject suggestions.
6. Work exceptions (unmatched, ambiguous, amount/fee/date discrepancies, currency mismatch, duplicates) to resolution.
7. Create typed adjustments (separate records; approvals enforced server-side), finalize runs, export formula-safe CSV.
8. Verify the hash-chained audit log at any time.

## Non-goals
Not a payment processor, bank, general ledger, or money-transfer system. No regulatory certification claim. No PAN/CVV handling. Live bank/provider connections only with genuine credentials/docs (not implemented; file imports + API only).

## Roles
owner, admin, import_operator, reconciliation_operator, reviewer, approver, auditor, read_only. Separation of duties is an organization policy enforced in the backend.
