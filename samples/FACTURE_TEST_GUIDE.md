# Facture test files — try before the video

Two ready-to-import files in `samples/`:

| File | Rows | What it is |
|---|---|---|
| `demo_factures_clients.csv` | 11 | French-style customer invoices + one credit note (`Avoir`) |
| `demo_releve_bancaire.csv` | 10 | Bank statement lines that settle (or don't) those invoices |

Both files are **UTF-8 (with BOM)**, delimiter `;`, dates `dd/mm/yyyy`, decimals with comma,
thousands separator = space, and **no currency column** (use default currency `DZD`).

## 1. Create a clean workspace
Open http://127.0.0.1:3105 → **Register** → name it whatever you like (e.g. "Démo Factures").
(Using a fresh org gives a clean audit log; the pre-seeded `demo@match.local` workspace is
labelled SYNTHETIC DEMO DATA.)

## 2. Sources & Profiles — create two accounts
| Account name | Type |
|---|---|
| `Factures clients` | internal |
| `Banque` | bank |

## 3. Create the two import profiles
**Profile A — Factures clients CSV** (account: Factures clients)
- Sign convention: `SIGNED_AS_PROVIDED`
- Default currency: `DZD`
- Date format: `%d/%m/%Y` · Decimal: `,` · Thousands: `space` · CSV delimiter: `;` · Encoding: `UTF-8`
- Column mapping:
  - external reference → `N° Facture`
  - amount → `Montant TTC`
  - date → `Date facture`
  - type → `Type`  (`Facture` → payment, `Avoir` → refund)
  - related ref → `Réf. liée`
  - currency / fee / direction → leave empty
- (`Client` column is left unmapped and still kept in raw evidence.)

**Profile B — Relevé bancaire CSV** (account: Banque)
- Sign convention: `CREDIT_POSITIVE`
- Default currency: `DZD`
- Date format: `%d/%m/%Y` · Decimal: `,` · Thousands: `space` · CSV delimiter: `;` · Encoding: `UTF-8`
- Column mapping:
  - external reference → `Référence`
  - amount → `Montant`
  - date → `Date opération`
  - type → `Type`  (`bank_credit` / `bank_debit` / `Avoir` → refund)
  - fee → `Frais`
  - related ref → `Réf. liée`
  - currency / direction → leave empty
- description / memo → `Libellé` (optional — lets the matcher find invoice references inside bank memos)
- (`Libellé` without a mapping is still kept as raw evidence.)

## 4. Import
**Import Batches** → select profile + account, upload the file, **Rows** → check all rows valid,
then **Commit valid rows**. Do it for both files (order doesn't matter).

## 5. Rule + run
**Rules** → create rule `facture-demo`, version 1, date tolerance **3**, fee tolerance **0.00**.
For these sample files tick **Allow unscoped exact-sum fallback (low confidence, unlinked; opt-in)** — the grouped transfer `VIR-GROUPE-0328` carries no invoice reference or counterparty; on real exports prefer reference/memo and counterparty scoping (then leave the fallback off).
**Runs & Matches** → Left = Factures clients batch, Right = Banque batch → **Run reconciliation**.

## 6. Expected result (check this before the video)
Left **33 270,25 DZD** (11 rows) · Right **24 695,75 DZD** (10 rows) · Residual **8 574,50 DZD** (exact)

| Group | Classification | Expected status | Equation |
|---|---|---|---|
| FAC-2026-001 ↔ FAC-2026-001 | EXACT_1_1 | **CONFIRMED** | 12 500,00 = 12 500,00 |
| FAC-2026-002 ↔ bank FAC-2026-002 (fee 30,00) | FEE_ADJUSTED | SUGGESTED | 4 250,50 = 4 220,50 + 30,00 |
| VIR-2503 ↔ FAC-2026-003 | SUGGESTED_UNIQUE_AMOUNT | SUGGESTED | 1 800,00 (different ref, same amount, within 3 days) |
| FAC-2026-004 ↔ 1 000,00 + 2 000,00 | PARTIAL_SETTLEMENT_1_N | SUGGESTED | 3 000,00 = 1 000,00 + 2 000,00 |
| FAC-2026-005 + FAC-2026-007 ↔ VIR-GROUPE-0328 | AGGREGATED_SETTLEMENT_N_1 | SUGGESTED | 980,25 + 640,00 = 1 620,25 |
| FAC-2026-010 ↔ AV-2026-010 (−3 200,00) | REFUND_LINKED | SUGGESTED | +3 200,00 / −3 200,00 (credit note) |
| FAC-2026-006 ↔ two bank credits 2 400,00 | AMBIGUOUS | AMBIGUOUS | must select **one** settlement (no selection → 422) |

Exceptions after the run (6): `AMBIGUOUS_MATCH` (FAC-2026-006), `AMOUNT_DISCREPANCY` (split payment
FAC-2026-004), `UNMATCHED_LEFT` ×3 (AV-2026-001 −4 250,50 ; FAC-2026-008 7 500,00 ; FAC-2026-009 1 250,00),
`UNMATCHED_RIGHT` (COMM-0326 −45,00 bank charges).

## 7. What to do on stage (the interesting part)
1. Open **Runs & Matches**, inspect a group's **Evidence** (equation, directions, fees).
2. **Confirm** the 5 SUGGESTED groups: each returns 200; control totals update immediately
   (Left line: confirmed + pending + ambiguous + unmatched).
3. On the **AMBIGUOUS** group: click **Confirm** without ticking → **422 rejected**.
   Tick the source row + **one** bank row → Confirm → 200. The other 2 400,00 alternative
   stays AMBIGUOUS (unconsumed), never counted as confirmed.
4. After all confirmations expected totals: **confirmed 8/8**, ambiguous right **1**, unmatched left **3**,
   unmatched right **1**. Confirmed left amounts **28 770,75 DZD**; confirmed right **22 340,75 DZD**
   (includes the −3 200,00 credit note). Conservation: confirmed + pending + ambiguous + unmatched
   = total rows on both sides.
5. **Exceptions**: resolve the three unmatched-left cases (e.g. "not yet paid / cancelled") — the run
   can now be finalized. (Exceptions you don't resolve require explicit acknowledgment.)
6. **Audit History → Verify audit chain** → `ok: true` (all v2 hashes). Export the run CSV.

## Notes
- If your own Excel file uses Windows-1252 encoding, choose **CSV encoding: Windows-1252**;
  if it uses commas as delimiter choose `,` etc. Column names must match your file exactly
  (case + accents). First row = header row; for XLSX the first worksheet is read and formula
  cells are rejected (never executed).
- No currency column? set **Default currency**. Mixed currencies in one file? map a currency column.
- Amounts that are not exactly representable in the currency (e.g. `0.005 USD`) are rejected
  row-by-row with the reason preserved — never rounded.
