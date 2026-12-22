"""Logical backup / verify / restore for Match databases (SQLite or PostgreSQL).

Usage (from repo root):
  python scripts/db_backup.py backup  --db-url "postgresql://..." --out backups/prod
  python scripts/db_backup.py verify  --file backups/prod/match-YYYYMMDD-HHMMSS.dump
  python scripts/db_backup.py restore --db-url "postgresql://..." --file <dump> --yes

For Neon use the UNPOOLED connection string (DATABASE_URL_UNPOOLED). The script
locates pg_dump/pg_restore on PATH or in the local pgserver installation.
Never commit backups or connection strings.
"""
from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))


def _sa_url(url: str) -> str:
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


def _enc_cell(v, col_type):
    from sqlalchemy import LargeBinary, DateTime, Numeric
    if v is None:
        return None
    if isinstance(col_type, LargeBinary):
        return {"$b": base64.b64encode(bytes(v)).decode()}
    if isinstance(col_type, DateTime):
        return {"$d": v.isoformat()}
    if isinstance(col_type, Numeric):
        return {"$n": str(v)}
    if isinstance(v, (datetime, date)):
        return {"$d": v.isoformat()}
    if isinstance(v, Decimal):
        return {"$n": str(v)}
    if isinstance(v, (bytes, bytearray, memoryview)):
        return {"$b": base64.b64encode(bytes(v)).decode()}
    return v


def _dec_cell(v, col_type):
    from sqlalchemy import LargeBinary, DateTime, Numeric
    if isinstance(v, dict) and "$b" in v:
        return base64.b64decode(v["$b"])
    if isinstance(v, dict) and "$d" in v:
        dt = datetime.fromisoformat(v["$d"])
        return dt
    if isinstance(v, dict) and "$n" in v:
        return Decimal(v["$n"])
    if v is None:
        return None
    if isinstance(col_type, DateTime) and isinstance(v, str):
        return datetime.fromisoformat(v)
    if isinstance(col_type, Numeric) and isinstance(v, str):
        return Decimal(v)
    return v


def _json_logical_backup(db_url: str, out: Path) -> Path:
    """Portable gzip-JSON logical dump of all application tables (fallback when
    pg_dump client lacks SSL support or is unavailable). Schema is managed by
    Alembic; this captures data + migration version + checksum."""
    from sqlalchemy import create_engine, text, select
    from app.database import Base
    from app import models  # noqa: F401  (register metadata)
    engine = create_engine(_sa_url(db_url) if not db_url.startswith("sqlite") else db_url,
                           connect_args={"prepare_threshold": None} if "psycopg" in _sa_url(db_url) else {})
    info = {"format": "match-json-v1", "created_at": datetime.now(timezone.utc).isoformat(),
            "alembic_version": None, "tables": {}}
    total = 0
    with engine.connect() as conn:
        try:
            info["alembic_version"] = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
        except Exception:
            pass
        for table in Base.metadata.sorted_tables:
            rows = conn.execute(select(table)).mappings().all()
            out_rows = []
            for row in rows:
                out_rows.append({c.name: _enc_cell(row[c.name], c.type) for c in table.columns})
            info["tables"][table.name] = out_rows
            total += len(out_rows)
    dest = out / f"match-{time.strftime('%Y%m%d-%H%M%S')}.json.gz"
    with gzip.open(dest, "wt", encoding="utf-8") as f:
        json.dump(info, f, ensure_ascii=False, sort_keys=True)
    engine.dispose()
    print(f"logical JSON backup: {total} rows across {len(info['tables'])} tables (alembic {info['alembic_version']})")
    return dest


def _json_logical_restore(db_url: str, file: str) -> None:
    from sqlalchemy import create_engine, text, insert
    from app.database import Base
    from app import models  # noqa: F401
    p = Path(file)
    with gzip.open(p, "rt", encoding="utf-8") as f:
        info = json.load(f)
    if info.get("format") != "match-json-v1":
        raise SystemExit("unsupported logical backup format")
    engine = create_engine(_sa_url(db_url) if not db_url.startswith("sqlite") else db_url,
                           connect_args={"prepare_threshold": None} if "psycopg" in _sa_url(db_url) else {})
    is_sqlite = db_url.startswith("sqlite")
    with engine.begin() as conn:
        if is_sqlite:
            conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
            for table in Base.metadata.sorted_tables:
                conn.execute(text(f'DELETE FROM "{table.name}"'))
        else:
            names = ", ".join(f'"{t.name}"' for t in Base.metadata.sorted_tables)
            conn.execute(text(f"TRUNCATE TABLE {names} RESTART IDENTITY CASCADE"))
        for table in Base.metadata.sorted_tables:
            rows = info["tables"].get(table.name, [])
            if not rows:
                continue
            converted = [{c.name: _dec_cell(row.get(c.name), c.type) for c in table.columns} for row in rows]
            conn.execute(insert(table), converted)
    engine.dispose()
    print(f"logical restore complete: {sum(len(v) for v in info['tables'].values())} rows")


def _tool(name: str) -> str:
    env = os.environ.get(name.upper() + "_PATH") or os.environ.get(name.upper())
    candidates = [env, shutil.which(name), shutil.which(name + ".exe")]
    for base in (ROOT / ".venv", Path(sys.prefix)):
        for p in base.glob(f"Lib/site-packages/pgserver/pginstall/bin/{name}*"):
            candidates.append(str(p))
        for p in base.glob(f"lib/python*/site-packages/pgserver/pginstall/bin/{name}"):
            candidates.append(str(p))
    for c in candidates:
        if c and Path(c).exists():
            return c
    raise SystemExit(f"could not locate {name}; install PostgreSQL client tools or set {name.upper()}_PATH")


def _norm_pg(url: str) -> str:
    if url.startswith("postgresql+psycopg://"):
        return "postgresql://" + url[len("postgresql+psycopg://"):]
    return url


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _sqlite_path(url: str) -> Path:
    p = url[len("sqlite:///"):] if url.startswith("sqlite:///") else url
    path = Path(p)
    if not path.is_absolute():
        path = ROOT / "backend" / path
    return path


def backup(db_url: str, out_dir: str) -> Path:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    if db_url.startswith("sqlite"):
        src = _sqlite_path(db_url)
        if not src.exists():
            raise SystemExit(f"SQLite database not found: {src}")
        dest = out / f"match-{stamp}.sqlite3"
        source = sqlite3.connect(str(src))
        target = sqlite3.connect(str(dest))
        try:
            source.backup(target)
        finally:
            target.close(); source.close()
    else:
        pg_url = _norm_pg(db_url)
        dest = out / f"match-{stamp}.dump"
        cmd = [_tool("pg_dump"), "--format=custom", "--no-owner", "--no-privileges",
               "--file", str(dest), pg_url]
        r = subprocess.run(cmd, text=True, capture_output=True)
        if r.returncode != 0:
            print("pg_dump unavailable/failed; falling back to logical JSON backup")
            if r.stderr:
                print("pg_dump:", r.stderr.strip().splitlines()[-1] if r.stderr.strip() else "")
            try:
                dest.unlink(missing_ok=True)
            except Exception:
                pass
            dest = _json_logical_backup(db_url, out)
    digest = _sha256(dest)
    dest.with_suffix(dest.suffix + ".sha256").write_text(f"{digest}  {dest.name}\n", encoding="utf-8")
    print(f"backup written: {dest} ({dest.stat().st_size} bytes)")
    print(f"sha256: {digest}")
    return dest


def verify(file: str) -> None:
    p = Path(file)
    if not p.exists():
        raise SystemExit(f"backup not found: {p}")
    side = p.with_suffix(p.suffix + ".sha256")
    if side.exists():
        expected = side.read_text(encoding="utf-8").split()[0]
        actual = _sha256(p)
        if expected != actual:
            raise SystemExit(f"CHECKSUM MISMATCH for {p}: expected {expected}, got {actual}")
        print("sha256: OK")
    if p.name.endswith(".json.gz") or p.suffix == ".gz":
        with gzip.open(p, "rt", encoding="utf-8") as f:
            info = json.load(f)
        if info.get("format") != "match-json-v1":
            raise SystemExit("unsupported logical backup format")
        rows = sum(len(v) for v in info.get("tables", {}).values())
        print(f"logical JSON backup OK ({len(info.get('tables', {}))} tables, {rows} rows, "
              f"alembic {info.get('alembic_version')})")
        return
    if p.suffix in (".sqlite3", ".db"):
        c = sqlite3.connect(str(p))
        try:
            ok = c.execute("PRAGMA integrity_check").fetchone()[0]
            tables = [r[0] for r in c.execute("select name from sqlite_master where type='table'")]
        finally:
            c.close()
        if ok != "ok":
            raise SystemExit(f"SQLite integrity_check failed: {ok}")
        print(f"SQLite backup OK ({len(tables)} tables)")
        return
    pg_restore = _tool("pg_restore")
    r = subprocess.run([pg_restore, "--list", str(p)], capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit(f"pg_restore --list failed: {r.stderr.strip()}")
    entries = [ln for ln in r.stdout.splitlines() if ln and not ln.startswith(";")]
    print(f"PostgreSQL custom dump OK ({len(entries)} TOC entries)")
    if "alembic_version" in r.stdout:
        print("migration table present: alembic_version")


def restore(db_url: str, file: str, yes: bool) -> None:
    if not yes:
        raise SystemExit("restore overwrites the target database; pass --yes after verifying the backup and target")
    p = Path(file)
    if not p.exists():
        raise SystemExit(f"backup not found: {p}")
    if db_url.startswith("sqlite"):
        dest = _sqlite_path(db_url)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, dest)
        print(f"SQLite restore complete: {dest}")
        return
    if p.name.endswith(".json.gz") or p.suffix == ".gz":
        _json_logical_restore(db_url, file)
        print("Restore complete. Verify with GET /ready and audit-chain verification.")
        return
    pg_url = _norm_pg(db_url)
    cmd = [_tool("pg_restore"), "--clean", "--if-exists", "--no-owner", "--no-privileges",
           "--exit-on-error", "--dbname", pg_url, str(p)]
    r = subprocess.run(cmd, text=True)
    if r.returncode != 0:
        raise SystemExit(f"pg_restore failed with exit code {r.returncode}")
    print("PostgreSQL restore complete. Verify with GET /ready and POST /api/v1/audit/verify.")


def main() -> int:
    ap = argparse.ArgumentParser(description="Match database backup/verify/restore")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("backup")
    b.add_argument("--db-url", default=os.environ.get("DATABASE_URL_UNPOOLED") or os.environ.get("DATABASE_URL", ""))
    b.add_argument("--out", default=str(ROOT / "backups"))
    v = sub.add_parser("verify")
    v.add_argument("--file", required=True)
    r = sub.add_parser("restore")
    r.add_argument("--db-url", default=os.environ.get("DATABASE_URL_UNPOOLED") or os.environ.get("DATABASE_URL", ""))
    r.add_argument("--file", required=True)
    r.add_argument("--yes", action="store_true")
    args = ap.parse_args()
    if args.cmd == "backup":
        if not args.db_url:
            raise SystemExit("--db-url (or DATABASE_URL) required")
        backup(args.db_url, args.out)
    elif args.cmd == "verify":
        verify(args.file)
    else:
        if not args.db_url:
            raise SystemExit("--db-url (or DATABASE_URL) required")
        restore(args.db_url, args.file, args.yes)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
