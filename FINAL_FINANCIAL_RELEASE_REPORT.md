# FINAL_FINANCIAL_RELEASE_REPORT.md — consolidated release verdicts (latest evidence)

Date: 2026-12-13 · Supersedes release-decision wording in earlier reports. One evidence set:
**108 tests** (SQLite + real PostgreSQL via `pg_verify.py`), GitHub Actions green incl. real
PostgreSQL + Redis services, real-Redis queue tests, WAL PITR drill, backup→restore drill,
browser smoke, live HTTP E2E, load/race probe, multi-worker soak. See `FINAL_RELEASE_REPORT.md`
Addenda #1–#4 for the full defect/fix history.

## Separate verdicts (never combined into one READY label)

### 1. Portfolio publication — **VERIFIED / APPROVED**
Public repo with complete docs, audit trail, and reproducible verification commands
(`scripts/run_acceptance.ps1`). Demo workspace is synthetic, labeled, and resettable
(`python -m app.demo_seed --reset`). No real financial data or credentials committed
(demo credentials are synthetic and refused in production).

### 2. Single-node production (controlled, internal finance-team use) — **APPROVED with conditions**
Conditions: `ENVIRONMENT=production` with a strong `MATCH_SECRET` (enforced at startup),
PostgreSQL (not SQLite) as the database, TLS terminated at the proxy, demo seed never run,
scheduled WAL backups + off-site encrypted bundles copied off-host, Redis optional
(DB-polling workers are authoritative and sufficient single-node).
Evidence: exact-Decimal/no-silent-rounding, explicit validated allocations, direction-aware
matching, DB-authoritative currencies, fencing, CAS approvals, hash-chained + anchored audit,
tenant isolation, durable jobs, verified backup/restore + WAL PITR.

### 3. Multi-instance production — **PARTIALLY VERIFIED (not yet approved)**
Proven on this host: 3 worker processes + 2 orgs + 6 async runs against shared PostgreSQL
(`scripts/soak_test.py` PASSED), atomic org quotas under lock, DB-backed throttling,
fencing across processes. **Not yet proven:** multi-HOST deployment (network-partitioned
workers/API nodes), load/soak at production scale, Redis HA/failover. Do not advertise
multi-instance readiness until a multi-host soak passes in your environment.

### 4. Internet-facing commercial use — **NOT VERIFIED / NOT APPROVED**
Missing before any internet exposure: real IdP registration + SSO tenant test (flow verified
locally against a signing fake IdP; your tenant registration is an operator step), org-level
MFA enrollment enforcement for all users (capability exists: `require_mfa` + enroll-scoped
tokens — must be enabled and monitored), WAF/edge rate limiting, automated off-site backup
verification on the production host, penetration testing, and compliance review. No regulatory
certification is claimed.

## Requirement classification (current run)
| Requirement | Verdict |
|---|---|
| Financial precision (no silent rounding, prec-50, NUMERIC(38,10) contract) | VERIFIED |
| Currency metadata authoritative + required currencies (DZD/AED/SAR/QAR/USD/EUR/GBP/JPY/KWD/BHD…) | VERIFIED |
| Direction-aware matching incl. fee equation + refund/reversal inverse | VERIFIED |
| Explicit validated allocations; USD 10-vs-20 rejected; unselected alternatives unresolved | VERIFIED |
| Control-total invariants (exactly-one-category, per-currency conservation) | VERIFIED |
| Legacy migration (controlled, dry-run, idempotent; no unsafe fallback) | VERIFIED |
| Worker fencing + stale-write rejection | VERIFIED |
| Redis/DB claim parity, atomic org quotas, delayed requeue (no early execution) | VERIFIED |
| PostgreSQL integration (108 tests) | VERIFIED |
| Real Redis integration | VERIFIED |
| Backup → restore (pg_dump drill) | VERIFIED |
| WAL point-in-time recovery drill | VERIFIED |
| Encrypted off-site bundle create/inspect | VERIFIED |
| Automated scheduled backups on this host | VERIFIED (Windows task executed; systemd units provided) |
| Multi-worker/multi-org soak (single host) | VERIFIED |
| Multi-host soak | NOT VERIFIED |
| Real SSO tenant registration/test | NOT VERIFIED (operator step; flow verified locally) |
| Demo workspace (synthetic, resettable, labeled) | VERIFIED |
| GitHub Actions CI | VERIFIED (green runs incl. 49047788297, 49049172608 and latest) |

## Remaining risks
See `REMAINING_RISKS.md`. In short: SSO tenant registration, multi-host soak, off-host backup
copies in your environment, internet-facing hardening (WAF/MFA enforcement policy), and
compliance review remain operator/deployment responsibilities — the code paths for all of them
exist and are tested where testable on this machine.
