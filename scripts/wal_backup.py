"""Automated WAL-based backups for Match's PostgreSQL.

Subcommands:
  backup  --db-url URL --backup-dir DIR [--retain-days N]
          Takes a streaming base backup (pg_basebackup -X stream), forces a WAL
          switch so recent WAL is archived promptly, prunes old backups.
  daemon  --db-url URL --backup-dir DIR --interval-seconds N [--retain-days N]
          Loops `backup` forever (run under systemd/supervisor/Task Scheduler).

Server prerequisites (set in postgresql.conf at cluster init, see
scripts/wal_restore_verify.py for a worked example):
  wal_level = replica
  archive_mode = on
  archive_command = '<copy %p to ARCHIVE_DIR/%f>'   (must exit 0, idempotent)
With continuous archiving + periodic base backups you can point-in-time
recover: restore latest base backup, set restore_command to fetch from
ARCHIVE_DIR, touch recovery.signal, start — PostgreSQL replays WAL to the
target time / end of archive.
"""
import argparse, os, shutil, subprocess, sys, time
from datetime import datetime, timedelta
from pathlib import Path


def pg_bin(name: str) -> Path:
    import pgserver
    return Path(pgserver.__file__).parent / "pginstall" / "bin" / name


def _run(cmd: list[str]) -> None:
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"command failed {' '.join(cmd[:2])}...:\n{(r.stderr or r.stdout)[-1500:]}")


def base_backup(db_url: str, backup_dir: Path) -> Path:
    backup_dir.mkdir(parents=True, exist_ok=True)
    dest = backup_dir / ("base-" + datetime.now().strftime("%Y%m%d-%H%M%S"))
    if dest.exists():
        shutil.rmtree(dest)
    # NOTE: pg_basebackup rejects URI strings after --dbname (parsed as conninfo
    # key=value); pass host/port/user/dbname as separate flags.
    from urllib.parse import urlparse
    u = urlparse(db_url)
    args = [str(pg_bin("pg_basebackup.exe")), "-D", str(dest), "-X", "stream", "--checkpoint=fast", "-v"]
    if u.hostname:
        args += ["-h", u.hostname]
    if u.port:
        args += ["-p", str(u.port)]
    if u.username:
        args += ["-U", u.username]
    # This build takes no positional dbname; select the database via PGDATABASE.
    if u.path and u.path != "/":
        os.environ["PGDATABASE"] = u.path.lstrip("/")
    _run(args)
    # Force WAL switch so the just-backup WAL segment reaches the archive promptly.
    _run([str(pg_bin("psql.exe")), db_url, "-q", "-c", "SELECT pg_switch_wal();"])
    return dest


def prune(backup_dir: Path, retain_days: int) -> int:
    cutoff = datetime.now() - timedelta(days=retain_days)
    removed = 0
    for d in sorted(backup_dir.glob("base-*")):
        if d.is_dir() and datetime.fromtimestamp(d.stat().st_mtime) < cutoff:
            shutil.rmtree(d, ignore_errors=True)
            removed += 1
    return removed


def do_backup(db_url: str, backup_dir: Path, retain_days: int) -> Path:
    dest = base_backup(db_url, backup_dir)
    removed = prune(backup_dir, retain_days)
    print(f"base backup: {dest} (pruned {removed} older than {retain_days}d)", flush=True)
    return dest


def main() -> None:
    ap = argparse.ArgumentParser(description="Match WAL backup automation")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("backup", "daemon"):
        sp = sub.add_parser(name)
        sp.add_argument("--db-url", required=True, help="postgresql:// URI (e.g. from pgserver or your PG)")
        sp.add_argument("--backup-dir", required=True)
        sp.add_argument("--retain-days", type=int, default=7)
        if name == "daemon":
            sp.add_argument("--interval-seconds", type=int, default=86400)
    args = ap.parse_args()
    backup_dir = Path(args.backup_dir)
    if args.cmd == "backup":
        do_backup(args.db_url, backup_dir, args.retain_days)
    else:
        while True:
            try:
                do_backup(args.db_url, backup_dir, args.retain_days)
            except Exception as e:
                print(f"backup failed (will retry next interval): {e}", flush=True)
            time.sleep(args.interval_seconds)


if __name__ == "__main__":
    main()
