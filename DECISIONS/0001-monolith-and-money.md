# ADR 0001 — Modular monolith; Decimal money; file imports first

- **Context:** Match needs correctness, auditability, and operability by a small team on modest hardware (spec §4, §18).
- **Decision:** Single FastAPI monolith + PostgreSQL + filesystem object storage; React/TS SPA. Money is `Decimal`/`NUMERIC(38,10)` quantized to ISO-4217 minor units; unrepresentable imports are rejected, never rounded. Initial integrations are secure file imports (CSV/XLSX) with explicit profiles — no live bank/provider connectors without genuine credentials and docs.
- **Consequences:** Simple deployment and transactional integrity; synchronous bounded reconciliation (async workers are a future, measured step); storage volume must be backed up/encrypted like the database.
