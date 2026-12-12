"""Real PostgreSQL backup -> restore verification (embedded pgserver, no Docker).

1. Starts cluster A, migrates, seeds deterministic data via the API (TestClient
   in a subprocess), captures marker totals + stored-file checksums.
2. pg_dump cluster A + snapshot of the file-storage dir.
3. Starts fresh cluster B, migrates (empty), restores dump + storage snapshot.
4. Verifies in a subprocess: login, transaction counts, run control totals,
   audit chain, currency metadata versions, stored-file checksums.
Prints measured dump/restore durations. Exits non-zero on any mismatch.
"""
import hashlib, json, os, shutil, subprocess, sys, tempfile, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable


def pg_bin(name):
    import pgserver
    return Path(pgserver.__file__).parent / "pginstall" / "bin" / name


def run(cmd, env, cwd=None):
    r = subprocess.run(cmd, cwd=cwd or ROOT, env=env, capture_output=True, text=True)
    if r.returncode != 0:
        print("FAILED:", " ".join(cmd[:3]), "\n", (r.stdout or "")[-1500:], (r.stderr or "")[-1500:])
        sys.exit(r.returncode)
    return r


SEED_SCRIPT = r'''
import json, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
from fastapi.testclient import TestClient
from app.main import app
cfg = {"column_mapping": {"external_reference": "reference", "amount": "amount", "currency": "currency",
                         "transaction_type": "type", "transaction_date": "date", "fee_amount": "fee",
                         "related_reference": "related_ref"},
       "date_format": "%Y-%m-%d", "decimal_separator": ".", "thousands_separator": ",",
       "required_columns": ["external_reference", "amount", "currency", "transaction_date"]}
with TestClient(app) as c:
    r = c.post("/api/v1/auth/register", json={"org_name": "Backup Co", "email": "backup@test.local", "password": "backup-pass-123"})
    H = {"Authorization": f"Bearer {r.json()['access_token']}"}
    ids = {}
    for name, fn in [("Orders", "orders.csv"), ("Provider", "provider_settlement.csv")]:
        a = c.post("/api/v1/accounts", json={"name": name}, headers=H).json()
        p = c.post("/api/v1/import-profiles", json={"account_id": a["id"], "name": name, "version": 1, "config": cfg}, headers=H).json()
        data = (Path(os.environ["MATCH_ROOT"]) / "samples" / fn).read_bytes()
        up = c.post("/api/v1/imports", headers=H, data={"profile_id": p["id"], "account_id": a["id"]},
                    files={"file": (fn, data, "text/csv")}).json()
        c.post(f"/api/v1/imports/{up['id']}/commit", json={"accept_invalid_excluded": True}, headers=H)
        ids[name] = up["id"]
    rule = c.post("/api/v1/rules", json={"name": "backup-rule", "version": 1, "config": {}}, headers=H).json()
    run = c.post("/api/v1/runs", json={"rule_id": rule["id"], "left_batch_ids": [ids["Orders"]], "right_batch_ids": [ids["Provider"]]}, headers=H).json()
    ov = c.get("/api/v1/reports/overview", headers=H).json()
    av = c.get("/api/v1/audit/verify", headers=H).json()
    marker = {"run_id": run["id"], "control_totals": run["control_totals"], "transactions": ov["total_transactions"],
              "totals_by_currency": ov["totals_by_currency"], "audit_ok": av["ok"]}
    Path(os.environ["MARKER"]).write_text(json.dumps(marker), encoding="utf-8")
    print("SEED OK", marker["transactions"], marker["control_totals"]["matched_left_count"])
'''
SEED_SCRIPT = "from pathlib import Path\n" + SEED_SCRIPT

VERIFY_SCRIPT = r'''
import json, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
from app.main import app
from fastapi.testclient import TestClient
marker = json.loads(Path(os.environ["MARKER"]).read_text(encoding="utf-8"))
with TestClient(app) as c:
    r = c.post("/api/v1/auth/login", json={"email": "backup@test.local", "password": "backup-pass-123"})
    assert r.status_code == 200, r.text
    H = {"Authorization": f"Bearer {r.json()['access_token']}"}
    run = c.get(f"/api/v1/runs/{marker['run_id']}", headers=H)
    assert run.status_code == 200, run.text
    assert run.json()["control_totals"] == marker["control_totals"], (run.json()["control_totals"], marker["control_totals"])
    ov = c.get("/api/v1/reports/overview", headers=H).json()
    assert ov["total_transactions"] == marker["transactions"], ov
    assert ov["totals_by_currency"] == marker["totals_by_currency"], ov
    av = c.get("/api/v1/audit/verify", headers=H).json()
    assert av["ok"] is True, av
    from app.database import SessionLocal
    from app.models import Currency
    from sqlalchemy import select, func
    db = SessionLocal()
    vers = db.execute(select(func.max(Currency.metadata_version))).scalar()
    codes = {r.code for r in db.execute(select(Currency)).scalars().all()}
    db.close()
    assert vers == 1 and {"USD", "AED", "DZD", "KWD"}.issubset(codes), (vers, codes)
    print("VERIFY OK", ov["total_transactions"], "audit events:", av["checked"], "currency max version:", vers)
'''
VERIFY_SCRIPT = "from pathlib import Path\n" + VERIFY_SCRIPT


def main():
    import pgserver
    tmp = Path(tempfile.mkdtemp(prefix="match-backup-"))
    (tmp / "seed.py").write_text(SEED_SCRIPT.replace('os.path.dirname(__file__), "..", "backend"',
                                                     repr(str(ROOT / "backend"))), encoding="utf-8")
    # fix sys.path lines to absolute backend path (helper lives in temp dir)
    for name in ("seed.py",):
        p = tmp / name
        t = p.read_text(encoding="utf-8").replace('os.path.join(os.path.dirname(__file__), "..", "backend")',
                                                  repr(str(ROOT / "backend")))
        p.write_text(t, encoding="utf-8")
    (tmp / "verify.py").write_text(VERIFY_SCRIPT.replace(
        'os.path.join(os.path.dirname(__file__), "..", "backend")', repr(str(ROOT / "backend"))), encoding="utf-8")

    print("== cluster A ==")
    srv_a = pgserver.get_server(str(tmp / "pgA"))
    uri_a = srv_a.get_uri()
    env_a = {**os.environ, "DATABASE_URL": uri_a.replace("postgresql://", "postgresql+psycopg://", 1),
             "MATCH_STORAGE_DIR": str(tmp / "storageA"), "MATCH_ROOT": str(ROOT),
             "MARKER": str(tmp / "marker.json"), "MATCH_SECRET": "backup-verify-secret-not-for-production-1"}
    run([PY, "-m", "alembic", "upgrade", "head"], env_a, cwd=str(ROOT / "backend"))
    r = run([PY, str(tmp / "seed.py")], env_a)
    print(r.stdout.strip().splitlines()[-1] if r.stdout.strip() else "seeded")
    marker = json.loads((tmp / "marker.json").read_text(encoding="utf-8"))

    def checksums(base: Path):
        out = {}
        for p in sorted(base.rglob("*")):
            if p.is_file():
                out[p.relative_to(base).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
        return out
    files_before = checksums(tmp / "storageA")
    print(f"stored files: {len(files_before)}")

    print("== pg_dump ==")
    t0 = time.time()
    dump = tmp / "backup.sql"
    run([str(pg_bin("pg_dump.exe")), "--no-owner", "--no-privileges", "-f", str(dump), uri_a], env_a)
    dump_s = time.time() - t0
    shutil.copytree(tmp / "storageA", tmp / "storage-backup")
    print(f"dump: {dump.stat().st_size // 1024} KB in {dump_s:.1f}s")

    print("== cluster B (clean) + restore ==")
    srv_b = pgserver.get_server(str(tmp / "pgB"))
    uri_b = srv_b.get_uri()
    env_b = {**env_a, "DATABASE_URL": uri_b.replace("postgresql://", "postgresql+psycopg://", 1),
             "MATCH_STORAGE_DIR": str(tmp / "storageB")}
    # Restore into a TRULY EMPTY database (dump carries schema + alembic_version).
    t0 = time.time()
    run([str(pg_bin("psql.exe")), "-v", "ON_ERROR_STOP=1", "-q", "-f", str(dump), uri_b], env_b)
    run([PY, "-m", "alembic", "upgrade", "head"], env_b, cwd=str(ROOT / "backend"))  # no-op at head
    restore_s = time.time() - t0
    shutil.copytree(tmp / "storage-backup", tmp / "storageB")
    files_after = checksums(tmp / "storageB")
    assert files_after == files_before, "stored-file checksums differ after restore"
    print(f"restore: {restore_s:.1f}s · file checksums identical ({len(files_after)} files)")

    r = run([PY, str(tmp / "verify.py")], env_b)
    print(r.stdout.strip().splitlines()[-1] if r.stdout.strip() else "verified")
    srv_a.cleanup(); srv_b.cleanup()
    print(f"\nBACKUP/RESTORE VERIFIED · dump {dump_s:.1f}s · restore {restore_s:.1f}s · "
          f"RPO = dump moment (no WAL archiving in this drill) · RTO approx restore+verify {restore_s:.1f}s+")
    print(f"marker: transactions={marker['transactions']} matched_left={marker['control_totals'].get('matched_left_count')}")


if __name__ == "__main__":
    main()
