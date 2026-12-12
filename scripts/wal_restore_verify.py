"""Point-in-time recovery drill with WAL archiving (embedded PostgreSQL).

Proves: base backup taken BEFORE seeding, then data written, WAL archived on
switch, primary stopped hard (immediate), restore = base backup + replay
archived WAL -> all post-backup transactions recovered. No Docker needed.

Usage: python scripts/wal_restore_verify.py
"""
import json, os, shutil, socket, subprocess, sys, tempfile, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable


def pg_bin(name: str) -> Path:
    import pgserver
    return Path(pgserver.__file__).parent / "pginstall" / "bin" / name


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def run(cmd, env=None, check=True, timeout=180, cwd=None):
    r = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=timeout, cwd=cwd)
    if check and r.returncode != 0:
        print("FAILED:", " ".join(str(c) for c in cmd[:3]))
        print((r.stdout or "")[-1200:])
        print((r.stderr or "")[-1200:])
        raise SystemExit(r.returncode)
    return r


ARCHIVE_HELPER = r'''
import shutil, sys, pathlib
src, dst_dir = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
dst_dir.mkdir(parents=True, exist_ok=True)
dst = dst_dir / sys.argv[3] if len(sys.argv) > 3 else dst_dir / src.name
if not dst.exists():
    shutil.copyfile(src, dst)
'''
RESTORE_HELPER = r'''
import shutil, sys, pathlib
archive_dir, wal_file, target = pathlib.Path(sys.argv[1]), sys.argv[2], pathlib.Path(sys.argv[3])
src = archive_dir / wal_file
if not src.exists():
    sys.exit(1)  # end of WAL archive: PostgreSQL promotes
shutil.copyfile(src, target)
'''


def wait_ready(uri: str, timeout=60):
    import psycopg
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            with psycopg.connect(uri) as c:
                c.execute("SELECT 1")
            return
        except Exception as e:
            last = e
            time.sleep(0.5)
    raise RuntimeError(f"postgres not ready: {last}")


def psql(uri: str, sql: str) -> str:
    # Options MUST precede the connection string (psql treats trailing
    # options after dbname as positional arguments and ignores them).
    r = run([str(pg_bin("psql.exe")), "-tAqc", sql, uri], timeout=15)
    return r.stdout.strip()


def run_pgctl(args: list[str], log_path: Path) -> None:
    """pg_ctl daemonizes: NEVER capture its stdout via pipes (the postmaster
    inherits them and subprocess.run waits forever). Redirect to a log file."""
    with open(log_path, "ab") as log:
        subprocess.run([str(pg_bin("pg_ctl.exe"))] + args, stdout=log, stderr=subprocess.STDOUT, timeout=120)


def main() -> None:
    import uuid as _uuid
    drill = ROOT / (".wal-drill-" + _uuid.uuid4().hex[:8])
    drill.mkdir(parents=True)
    archive_dir = drill / "wal-archive"
    pgA, pgB = drill / "pgA", drill / "pgB"
    port_a, port_b = free_port(), free_port()
    uri_a_db = f"postgresql://postgres@127.0.0.1:{port_a}/match"
    env_a = {**os.environ,
             "DATABASE_URL": uri_a_db.replace("postgresql://", "postgresql+psycopg://", 1),
             "MATCH_STORAGE_DIR": str(drill / "storage"),
             "MATCH_ROOT": str(ROOT), "MARKER": str(drill / "marker.json"),
             "MATCH_SECRET": "wal-drill-secret-not-for-production-1234"}
    try:
        (drill / "archive_wal.py").write_text(ARCHIVE_HELPER)
        (drill / "restore_wal.py").write_text(RESTORE_HELPER)
        print("== initdb cluster A (wal_level=replica, archive_mode=on) ==")
        run([str(pg_bin("initdb.exe")), "-D", str(pgA), "-U", "postgres", "--auth=trust", "-E", "UTF8"])
        conf = pgA / "postgresql.conf"
        # Forward slashes only: backslashes are escape chars in postgresql.conf
        # values and would corrupt Windows paths in archive_command.
        py_posix = Path(PY).as_posix()
        arch_posix = archive_dir.as_posix()
        helper_posix = (drill / "archive_wal.py").as_posix()
        with conf.open("a", encoding="utf-8") as f:
            f.write(f"\nwal_level = replica\narchive_mode = on\n"
                    f"archive_command = '{py_posix} {helper_posix} %p {arch_posix} %f'\n"
                    f"max_wal_senders = 4\n")
        run_pgctl(["-D", str(pgA), "-o", f"-p {port_a} -h 127.0.0.1",
                   "-l", str(drill / "pgA.log"), "start"], drill / "pgctl-A.log")
        wait_ready(uri_a_db.replace("/match", "/postgres"))
        run([str(pg_bin("createdb.exe")), "-h", "127.0.0.1", "-p", str(port_a), "-U", "postgres", "match"])
        run([PY, "-m", "alembic", "upgrade", "head"], env=env_a, cwd=str(ROOT / "backend"))

        print("== base backup BEFORE seed (PITR point) ==")
        t0 = time.time()
        base1 = drill / "base1"
        run([str(pg_bin("pg_basebackup.exe")), "-D", str(base1), "-X", "stream", "--checkpoint=fast",
             "--dbname=" + uri_a_db])
        print(f"base backup in {time.time() - t0:.1f}s")

        print("== seed via API (writes only exist in WAL after this point) ==")
        seed = drill / "seed.py"
        seed.write_text(ROOT.joinpath("scripts/backup_restore_verify.py").read_text(encoding="utf-8")
                        .split("SEED_SCRIPT = r'''")[1].split("'''")[0]
                        .replace("backup@test.local", "wal@test.local")
                        .replace("backup-pass-123", "wal-pass-12345")
                        .replace('os.path.join(os.path.dirname(__file__), "..", "backend")', repr(str(ROOT / "backend")))
                        .replace('Path(os.environ["MATCH_ROOT"])', 'Path(os.environ["MATCH_ROOT"])'))
        seed.write_text("from pathlib import Path\n" + seed.read_text(encoding="utf-8"))
        r = run([PY, str(seed)], env={**env_a})
        print(r.stdout.strip().splitlines()[-1])
        marker = json.loads((drill / "marker.json").read_text(encoding="utf-8"))
        psql(uri_a_db, "SELECT pg_switch_wal();")
        psql(uri_a_db, "CHECKPOINT;")
        # Wait for the archiver to finish segment files (a hard stop mid-archive
        # leaves .partial files that restore_command cannot use).
        deadline = time.time() + 120
        archived = []
        stable_polls = 0
        last_complete = -1
        while time.time() < deadline:
            archived = sorted(p.name for p in archive_dir.glob("*")) if archive_dir.exists() else []
            partials = [a for a in archived if a.endswith(".partial")]
            complete = [a for a in archived if not a.endswith((".partial", ".backup")) and "." not in a]
            if not partials and len(complete) >= 2 and len(complete) == last_complete:
                stable_polls += 1
                if stable_polls >= 3:
                    break
            else:
                stable_polls = 0
            last_complete = len(complete)
            time.sleep(2)
        print(f"archived WAL segments: {len(archived)} {archived}")
        assert archived and not any(a.endswith(".partial") for a in archived), \
            f"WAL archiving incomplete: {archived}"

        print("== hard stop primary (immediate) ==")
        run_pgctl(["-D", str(pgA), "-m", "immediate", "stop"], drill / "pgctl-stopA.log")

        print("== restore B: base backup + WAL replay to end of archive ==")
        shutil.copytree(base1, pgB)
        (pgB / "postgresql.auto.conf").write_text(
            f"restore_command = '{Path(PY).as_posix()} {(drill / 'restore_wal.py').as_posix()} {archive_dir.as_posix()} %f %p'\n"
            f"recovery_target_action = 'promote'\n", encoding="utf-8")
        (pgB / "recovery.signal").touch()
        t0 = time.time()
        run_pgctl(["-D", str(pgB), "-o", f"-p {port_b} -h 127.0.0.1",
                   "-l", str(drill / "pgB.log"), "start"], drill / "pgctl-B.log")
        uri_b_db = uri_a_db.replace(f":{port_a}/", f":{port_b}/")
        deadline = time.time() + 180
        attempt = 0
        while time.time() < deadline:
            attempt += 1
            try:
                in_rec = psql(uri_b_db, "SELECT pg_is_in_recovery();")
                print(f"promote poll #{attempt}: pg_is_in_recovery={in_rec!r}", flush=True)
                if in_rec.strip() == "f":
                    break
            except (SystemExit, subprocess.TimeoutExpired) as e:
                print(f"promote poll #{attempt}: not ready ({type(e).__name__})", flush=True)
            time.sleep(2)
        else:
            raise RuntimeError("cluster B did not promote within 120s")
        print(f"promoted after {time.time() - t0:.1f}s")

        print("== verify recovered data (existed ONLY via WAL replay) ==")
        verify = drill / "verify.py"
        verify.write_text(ROOT.joinpath("scripts/backup_restore_verify.py").read_text(encoding="utf-8")
                          .split("VERIFY_SCRIPT = r'''")[1].split("'''")[0]
                          .replace("backup@test.local", "wal@test.local")
                          .replace("backup-pass-123", "wal-pass-12345")
                          .replace('os.path.join(os.path.dirname(__file__), "..", "backend")', repr(str(ROOT / "backend"))))
        verify.write_text("from pathlib import Path\n" + verify.read_text(encoding="utf-8"))
        env_b = {**env_a, "DATABASE_URL": uri_b_db.replace("postgresql://", "postgresql+psycopg://", 1)}
        r = run([PY, str(verify)], env=env_b)
        print(r.stdout.strip().splitlines()[-1])
        print(f"\nWAL PITR VERIFIED · transactions={marker['transactions']} recovered from base+WAL · "
              f"archived segments={len(archived)}")
    finally:
        for d, p in ((pgA, port_a), (pgB, port_b)):
            if d.exists():
                try:
                    run_pgctl(["-D", str(d), "-m", "fast", "stop"], drill / "stop.log")
                except Exception:
                    pass
        if os.environ.get("WAL_DRILL_KEEP"):
            print(f"drill dir kept: {drill}")
        else:
            shutil.rmtree(drill, ignore_errors=True)


if __name__ == "__main__":
    main()
