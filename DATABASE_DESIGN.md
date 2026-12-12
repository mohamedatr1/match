# DATABASE_DESIGN.md

PostgreSQL is authoritative in production (`NUMERIC(38,10)` for amounts, Python `Decimal`); SQLite is a local-dev substitute only (same models/tests; CI runs real PostgreSQL).

## Tables (23 incl. `alembic_version`)
Organizations, Users, ApiKeys, Currencies, FinancialAccounts, DataSources, ImportProfiles, ImportBatches, SourceRecords, NormalizedTransactions, ReconciliationRules, ReconciliationRuns, MatchGroups, MatchGroupMembers, MatchCandidates, MatchDecisions, ExceptionCases, Comments, Adjustments, Approvals, AuditEvents, ExportRecords.

## Integrity guarantees in the database
- FKs everywhere; `org_id` on every tenant table (indexed).
- `ImportBatches`: UNIQUE(org_id, checksum) — duplicate uploads rejected at DB level; status CHECK.
- `NormalizedTransaction`: UNIQUE(source_record_id) — one normalized row per evidence row; direction CHECK; fee ≥ 0 CHECK; indexes on (org,currency,external_reference) and (org,batch).
- `MatchGroupMember`: UNIQUE(run_id, transaction_id) — a transaction joins at most one group per run.
- `ImportProfile`/`ReconciliationRule`: UNIQUE(org,name,version) — versions immutable.
- `AuditEvent`: per-org (org_id, seq) index; hash chain verified by recomputation.
- State CHECKs on batch/run/match/exception/adjustment statuses.

## Money representation
`NUMERIC(38,10)` columns holding values already quantized to the currency's ISO-4217 minor unit (JPY 0, USD/EUR 2, BHD 3…). Import parsing refuses values not exactly representable — never silently rounds evidence (`financial.validate_amount_for_currency`).

## Migrations
Alembic baseline `0001_initial` creates the schema from model metadata; verified from an empty database locally (SQLite) and in CI (PostgreSQL). Future changes should be incremental Alembic revisions, not metadata edits alone.
