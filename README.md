# Match — Financial Reconciliation & Data Integrity Platform

Match identifies and explains discrepancies between independent financial data
sources (internal orders, payment-provider settlements, bank statements). It
preserves original imported evidence, uses exact `Decimal` arithmetic
everywhere, never mixes currencies, never auto-confirms ambiguous matches, and
records every important action in a hash-chained audit log.

## Quick start (no Docker — recommended on this machine)

```powershell
.\start.bat                      # or: .\scripts\start.ps1
# builds the UI and serves API+UI single-origin on http://127.0.0.1:8011
# first run also: alembic upgrade head + synthetic demo seed
# login: demo@match.local / Demo-pass-123
```

Dev mode with hot reload: `.\scripts\start.ps1 -Dev` (API :8011, UI :5174).

> Ports are 8011/5174 (not 8000/5173) because 8000/5173 can be occupied by other
> apps — a port collision there was the cause of a login "Not Found" bug: requests
> hit the wrong server. The single-origin serving + unreachable-API error message
> in the UI now make that failure impossible to misdiagnose.

Manual equivalent:

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r backend\requirements.txt
cd backend; $env:DATABASE_URL="sqlite:///./match.db"; ..\.venv\Scripts\python -m alembic upgrade head
..\venv\Scripts\python -m app.seed
..\venv\Scripts\python -m uvicorn app.main:app --port 8011
cd ..\frontend; npm install; npm run build   # built UI is served by the API on :8011
```

## Optional: Docker Compose (PostgreSQL)

```bash
cp .env.example .env   # set MATCH_SECRET and POSTGRES_PASSWORD
docker compose up --build
# frontend http://localhost:5174  ·  API docs http://localhost:8011/docs
```

## Tests

```powershell
.\.venv\Scripts\python -m pytest backend\tests -q        # 87 tests (SQLite; install via backend\requirements-dev.txt)
.\.venv\Scripts\python scripts\pg_verify.py                # 87 tests on real PostgreSQL (embedded, no Docker) + PG perf
.\.venv\Scripts\python scripts\load_test.py                # concurrent reads + confirm/finalize race invariants (live server)
.\.venv\Scripts\python scripts\wal_restore_verify.py       # WAL point-in-time recovery drill (base backup + replay)
.\scripts\run_acceptance.ps1                               # full acceptance suite (SQLite+PG+backups+live checks)
npm run build --prefix frontend                            # type-check + production build
node frontend\browser_smoke.mjs                            # Playwright browser smoke (installed Chromium-family)
.\.venv\Scripts\python scripts\e2e_live.py                 # 25 live HTTP checks against the RUNNING server (:8011)
.\.venv\Scripts\python scripts\perf.py 5000                # measured engine probe (see TESTING.md)
.\.venv\Scripts\python scripts\generate_all_project.py      # writes all_project_match.md (docs+codebase, no caches/temp)
```

## Layout

- `backend/app/` — FastAPI API, models, importer, deterministic engine, audit, security
- `backend/migrations/` — Alembic (baseline `0001_initial` from model metadata)
- `backend/tests/` — financial, import/security, matching-engine, and E2E tests
- `frontend/src/` — React + TypeScript operational UI (all data from the real API)
- `samples/` — synthetic CSV datasets only (never real financial data)
- `docs/` — product, architecture, integrity, security, testing, operations docs

See `PRODUCT_SPEC.md`, `ARCHITECTURE.md`, and `docs/OPERATIONS.md` to run and
deploy. Match makes no regulatory-certification claim and never processes
cardholder PAN/CVV.
