# ARCHITECTURE.md

Monolith-first (no microservices without a measured need):

```
Browser (React/TS, Vite) ──/api──> FastAPI (backend/app/main.py)
                                     ├─ importer.py   CSV/XLSX staging, validation, commit
                                     ├─ engine.py     deterministic matching (bounded)
                                     ├─ audit.py      per-org hash chain + verification
                                     ├─ security.py   PBKDF2 passwords, HMAC tokens, API-key hashing
                                     └─ financial.py  Decimal parsing/quantization, currency scales
                                          │
                                     PostgreSQL (prod) / SQLite (local dev)
                                     Object storage: local filesystem volume (S3-compatible swap-in point)
```

- **Tenant isolation:** every query is scoped by `org_id`; cross-tenant access returns 404 (tested).
- **Evidence separation:** `SourceRecord` (immutable original) → `NormalizedTransaction` (derived, only on commit) → `MatchGroup/MatchDecision` (decisions). Rules/imports never rewrite evidence.
- **Runs** snapshot left/right transaction IDs, rule version, and control totals → reproducible; new rule = new run.
- **Processing:** bounded engine (candidate/group limits, truncation flagged), synchronous by default; `async_mode` enqueues a durable PostgreSQL job executed by standalone workers (`python -m app.worker`, atomic claim + leases/heartbeats/retries/dead-letter, per-org concurrency limits), with optional Redis wake-up transport (`REDIS_URL`, DB remains authoritative). Run status is pollable via `GET /runs/{id}`.
- **HTTP middleware:** request-id (propagated to audit correlation ids), security headers/CSP, duration logging. Auth accepts Bearer (API), API key, or HttpOnly cookie + CSRF (browser).
- **Frontend:** single operational SPA (no fake data; empty states when the API has none), Haze-style theme (dark sidebar, topbar, hero banner, real-data SVG charts on Overview). In production the API serves the built SPA single-origin (catch-all route last; unknown `/api/*` still returns JSON 404) — canonical ports :8011 (single-origin) / :5174 (Vite dev), chosen to avoid collisions with other local apps.
