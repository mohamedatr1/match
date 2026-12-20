# PORTFOLIO_DEMO_GUIDE.md — walk the Match demo in 5 minutes

## Start
```powershell
.\start.bat          # builds UI + serves API/UI on http://127.0.0.1:3105 (first run: migrations + demo workspace)
```
Login: `demo@match.local` / `Demo-pass-123` (also `reviewer@match.local`, `importer@match.local`).
The UI shows a **SYNTHETIC DEMO DATA** banner everywhere in this workspace — every record is fictional.
For your own files in a client video: click **Register** on the login screen to create your own organization
(no synthetic banner), or use the demo workspace for the seeded walkthrough.

## Import your own facture / invoice file (live demo recipe)
1. **Sources & Profiles → Create account** (e.g. "Factures clients" / "Relevé bancaire").
2. **New import profile** — enter the exact column names from your file (first row = header row, first worksheet for XLSX):
   - external reference (invoice no.), amount (signed), date, and either a currency column or a **default currency**
   - optional: type column (default `payment`; aliases `invoice`/`facture` → payment, `avoir`/`credit_note` → refund), fee, related ref, direction column
   - choose the file's **date format** (`%d/%m/%Y` …), **decimal/thousands separators**, **CSV delimiter** (`,` `;` tab `|`), **CSV encoding** (UTF-8 / Windows-1252), and **sign convention** (`SIGNED_AS_PROVIDED`, `CREDIT_POSITIVE`, `DEBIT_POSITIVE`, `ABSOLUTE_WITH_DIRECTION`, `SOURCE_SPECIFIC_MAPPING`)
3. **Import Batches** — pick the profile + account, upload the file (CSV/XLSX), open **Rows** to see original evidence, per-row validity and exact rejection reasons, then **Commit valid rows** (invalid rows stay preserved, never imported).
4. Repeat for the counterpart file (e.g. bank statement: use `bank_credit` / `bank_debit` type or map to them; invoice `payment` matches `bank_credit` by reference+amount+date window).
5. **Rules** — set the date tolerance (days) and create a rule version.
6. **Runs & Matches** — choose left/right committed batches → run. Inspect evidence per group; ambiguous groups require ticking the actual allocation (validation is server-side; unbalanced selections are rejected 422); rejected alternatives stay unresolved; totals update once per decision.
7. **Exceptions**, **Approvals & Adjustments** (maker–checker), **Audit History → Verify audit chain**, **Export CSV**.

Demo workspace reset (never touches other orgs):
```powershell
cd backend; ..\.venv\Scripts\python -m app.demo_seed --reset
```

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

## Pre-video test files (facture scenario)
See `samples/FACTURE_TEST_GUIDE.md` for a ready pair of French-format files
(`samples/demo_factures_clients.csv` + `samples/demo_releve_bancaire.csv`), the exact profile
settings, expected classifications (exact, fee-adjusted, 1:N partial, N:1 aggregated, refund-linked,
ambiguous) and the expected control totals. The test is on an isolated DB; nothing is written to the demo workspace.

## Talking points (evidence over claims)
- “USD 10 cannot confirm against USD 20 of alternatives — the server demands an explicit selected allocation and rebalances from persisted amounts.”
- “Sign conventions are explicit per source: provider payouts, bank credits/debits normalize to one canonical direction before matching; opposite-direction records can never fee-match.”
- “Control totals conserve: every transaction is in exactly one category, per currency.”
- “Workers are fenced: a stale worker cannot overwrite a newer result.”
- “Run `scripts/run_acceptance.ps1` — 107 tests on SQLite + PostgreSQL, WAL PITR drill, browser smoke.”

## Honest boundaries to state
Single-node controlled deployment is the supported baseline. SSO/multi-host/internet-facing
items are implemented but require operator deployment steps — see `REMAINING_RISKS.md`.
