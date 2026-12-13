# REMAINING_RISKS.md — honest residual risks after final closure (2026-12-13)

## Deployment-tier risks (see FINAL_FINANCIAL_RELEASE_REPORT.md verdicts)

1. **SSO tenant registration (operator step).** OIDC flow, MFA, and org mapping are implemented
   and verified against a local signing IdP, but no real Azure/Google/etc. tenant has been
   registered/tested. Register a confidential client, set `SSO_*` env, and run one login before
   advertising SSO. Until then, password + TOTP MFA is the supported auth path.
2. **Multi-host scale-out unproven.** Single-host multi-process soak passes (3 workers × 2 orgs).
   Multi-host introduces clock/network/connection-pool variables not exercised here. Load-test
   in your environment before claiming multi-instance readiness.
3. **Off-site backups are operator-configured.** Encrypted bundles + WAL archiving + scheduled
   tasks/units are implemented and drill-verified locally; copying bundles off-host (and testing
   restore from the off-host copy) is a deployment step. RPO in drills = last archived WAL/base
   backup; production RPO depends on your schedule + archive_mode configuration.
4. **Internet-facing hardening.** Add WAF/edge rate limiting, enforce `require_mfa` org-wide with
   monitoring, rotate secrets, and get compliance review before any public exposure. No regulatory
   certification is claimed.
5. **Demo credentials.** Synthetic demo accounts (`demo@match.local` etc.) exist only in the demo
   workspace; the seeder refuses under `ENVIRONMENT=production`. Rotate/remove them outside demos.
   SQLite is dev-only for financial data (NUMERIC-via-REAL precision limits) — production must use
   PostgreSQL.

## Known technical limitations (accepted, documented)
- Oversized modules (`main.py`, `App.tsx`) retained deliberately; new responsibilities are in
  focused modules (`worker.py`, `queue.py`, `legacy_migration.py`, currency service in
  `financial.py`). Refactoring them is maintainability work, not a correctness blocker.
- Audit chain is tamper-evident, not legally immutable; external anchoring to independent
  append-only storage is implemented (`/audit/anchor`) — actually operating the external anchor
  (e.g. WORM bucket) is a deployment choice.
- FX conversion intentionally unsupported (no silent rate inference); matched currencies must agree.
- XLSX numeric cells are read as text via repr (formula cells rejected, never evaluated).
- GitHub Actions minutes on private repos previously caused runner-allocation failures; the repo
  is public now and CI runs green.

## What would change the verdicts
- SSO: one successful login against your real IdP → VERIFIED.
- Multi-instance: multi-host soak script run green in your topology → VERIFIED.
- Internet-facing: the controls above + pen test/compliance sign-off → reassess.
