# PORTFOLIO_DEMO_GUIDE.md — walk the Match demo in 5 minutes

## Start
```powershell
.\start.bat          # builds UI + serves API/UI on http://127.0.0.1:8011 (first run: migrations + demo seed)
```
Login: `demo@match.local` / `Demo-pass-123` (also `reviewer@match.local`, `importer@match.local`).
The UI shows a **SYNTHETIC DEMO DATA** banner everywhere in this workspace — every record is fictional.

## What to show (all persisted backend data, no mocks)
1. **Overview** — KPI cards, Recent runs (matched counts + residual), Recent imports, Needs attention, Exceptions by type, Balances by currency, Recent activity.
2. **Import Batches** — staged rows with validation evidence; try uploading `samples/european_format.csv` with decimal-comma profile to see exact parsing.
3. **Transactions** — click a row: original source text vs normalized signed amount, canonical direction, sign-convention evidence.
4. **Runs & Matches** — the seeded run explains itself: exact matches confirmed, fee-adjusted suggestions, a 1:N partial (ORD-2003 split), an AMBIGUOUS pair.
   - Try confirming the ambiguous group without selecting → rejected (422).
   - Check one settlement + the source → Confirm succeeds; the other alternative stays ambiguous/unmatched in totals.
5. **Exceptions** — unmatched/cancelled order with resolution history.
6. **Approvals & Adjustments** — the demo adjustment was created by the reviewer and approved by the owner (maker–checker); trying to self-approve returns 403.
7. **Audit History** — hash-chained events; click **Verify audit chain**.
8. **Reports** — export a run CSV (formula-injection escaped).

## Reset
```powershell
cd backend; ..\.venv\Scripts\python -m app.demo_seed --reset
```
Deletes only the demo organization and rebuilds the identical workspace.

## Talking points (evidence over claims)
- “USD 10 cannot confirm against USD 20 of alternatives — the server demands an explicit selected allocation and rebalances from persisted amounts.”
- “Sign conventions are explicit per source: provider payouts, bank credits/debits normalize to one canonical direction before matching; opposite-direction records can never fee-match.”
- “Control totals conserve: every transaction is in exactly one category, per currency.”
- “Workers are fenced: a stale worker cannot overwrite a newer result.”
- “Run `scripts/run_acceptance.ps1` — 87 tests on SQLite + PostgreSQL, WAL PITR drill, browser smoke.”

## Honest boundaries to state
Single-node controlled deployment is the supported baseline. SSO/multi-host/internet-facing
items are implemented but require operator deployment steps — see `REMAINING_RISKS.md`.
