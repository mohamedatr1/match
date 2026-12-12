# Changelog

## 1.1.0 — 2026-12-12 — Financial correctness & hardening
- Engine accounting redesign: confirmed / pending-review / ambiguous / unmatched categories with conservation invariant; manual decisions recompute persisted run totals.
- Exact amount validation everywhere (fees and adjustments included) against DB-authoritative currency metadata; overflow bounds; added AED/SAR/QAR/DZD/MAD/EGP/TRY/CNY/TND.
- Durable PostgreSQL job queue + standalone worker (leases, heartbeats, retries/backoff, dead-letter, per-org concurrency, idempotent execution).
- Transactional CAS updates for match confirm/reject, adjustment approval, finalization.
- Audit: UNIQUE(org, seq), concurrent-append retries, deletion-detection test.
- Verified backup→restore on embedded PostgreSQL (`scripts/backup_restore_verify.py`); PG perf probe.
- Seed refuses demo credentials in production; MIT LICENSE added.

## 1.0.0 — 2026-12-12 — Initial release
- FastAPI + PostgreSQL reconciliation platform: CSV/XLSX staging imports, deterministic matching engine, exceptions, maker–checker approvals, hash-chained audit, React UI, Docker Compose, live E2E + browser smoke verification.
