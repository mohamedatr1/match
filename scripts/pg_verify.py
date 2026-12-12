"""Verify Match against a REAL PostgreSQL without Docker (embedded pgserver).

Starts a throwaway PostgreSQL cluster in a temp dir, runs Alembic migrations
from empty, then the full pytest suite with TEST_DATABASE_URL pointing at it.
Usage: .venv\\Scripts\\python scripts\\pg_verify.py
Requires: pip install pgserver  (dev-only; production uses your own Postgres).
"""
import os, subprocess, sys, tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def main():
    import pgserver
    pgdata = os.path.join(tempfile.mkdtemp(prefix="match-pg-"), "data")
    srv = pgserver.get_server(pgdata)
    uri = srv.get_uri()  # postgresql://postgres:@...
    pg_url = uri.replace("postgresql://", "postgresql+psycopg://", 1)
    print("PostgreSQL URI:", uri)
    env = {**os.environ, "DATABASE_URL": pg_url, "TEST_DATABASE_URL": pg_url}
    env.setdefault("MATCH_SECRET", "pg-verify-secret-not-for-production-123456")
    py = sys.executable
    print("\n== alembic upgrade head (empty Postgres) ==")
    r = subprocess.run([py, "-m", "alembic", "upgrade", "head"], cwd=os.path.join(ROOT, "backend"), env=env)
    if r.returncode != 0:
        print("ALEMBIC FAILED"); srv.cleanup(); sys.exit(r.returncode)
    print("\n== pytest (real PostgreSQL) ==")
    r = subprocess.run([py, "-m", "pytest", "backend/tests", "-q"], cwd=ROOT, env=env)
    if r.returncode == 0:
        print("\n== perf probe 2000 pairs (real PostgreSQL) ==")
        subprocess.run([py, "scripts/perf.py", "2000"], cwd=ROOT, env=env)
    srv.cleanup()
    print("\nPG VERIFY:", "PASSED" if r.returncode == 0 else f"FAILED (exit {r.returncode})")
    sys.exit(r.returncode)


if __name__ == "__main__":
    main()
