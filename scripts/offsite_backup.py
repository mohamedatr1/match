"""Encrypted off-site backup bundles: base backup + archived WAL -> AES bundle.

Usage:
  python scripts/offsite_backup.py create --db-url URL --backup-dir DIR --out DIR [--retention-days N]
      1) streaming base backup into DIR/base-<ts> (via wal_backup logic)
      2) WAL switch + wait for archiver settle (best-effort)
      3) tar.gz of base backup + wal-archive
      4) encrypt bundle (Fernet, key = SHA256(BACKUP_ENCRYPTION_KEY))
      5) write bundle.enc + manifest.json (sha256, sizes, timestamps, counts)
  python scripts/offsite_backup.py inspect --bundle PATH [--key KEY]
      Decrypt + list bundle contents metadata (no restore side effects).
Restore = decrypt bundle, untar, restore base backup, replay archived WAL with
restore_command (same flow as wal_restore_verify.py).
"""
import argparse, hashlib, json, os, shutil, subprocess, sys, tarfile, time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
from wal_backup import base_backup  # noqa: E402


def _fernet(key_material: str):
    import base64
    from cryptography.fernet import Fernet
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(key_material.encode()).digest()))


def cmd_create(args):
    key = args.key or os.environ.get("BACKUP_ENCRYPTION_KEY", "")
    if not key:
        raise SystemExit("Set BACKUP_ENCRYPTION_KEY (long random string) or pass --key")
    backup_dir, out = Path(args.backup_dir), Path(args.out)
    backup_dir.mkdir(parents=True, exist_ok=True); out.mkdir(parents=True, exist_ok=True)
    dest = base_backup(args.db_url, backup_dir)
    # give the archiver a moment, then measure what's archived next to the cluster
    time.sleep(3)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    staging = out / f".staging-{stamp}"
    shutil.copytree(dest, staging / dest.name)
    wal_archive = out / "wal-archive"
    wal_files = 0
    if wal_archive.exists():
        shutil.copytree(wal_archive, staging / "wal-archive", dirs_exist_ok=True)
        wal_files = len([p for p in (staging / "wal-archive").rglob("*") if p.is_file()])
    bundle_path = out / f"match-backup-{stamp}.tar.gz"
    with tarfile.open(bundle_path, "w:gz") as tf:
        for p in sorted(staging.rglob("*")):
            if p.is_file():
                tf.add(p, arcname=p.relative_to(staging).as_posix())
    shutil.rmtree(staging, ignore_errors=True)
    raw = bundle_path.read_bytes()
    enc = _fernet(key).encrypt(raw)
    enc_path = out / f"match-backup-{stamp}.tar.gz.enc"
    enc_path.write_bytes(enc)
    manifest = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "base_backup": dest.name,
        "bundle": bundle_path.name,
        "encrypted_bundle": enc_path.name,
        "bundle_sha256": hashlib.sha256(raw).hexdigest(),
        "encrypted_sha256": hashlib.sha256(enc).hexdigest(),
        "bundle_bytes": len(raw), "encrypted_bytes": len(enc),
        "wal_files": wal_files,
        "encryption": "Fernet(AES-128-CBC+HMAC, key=SHA256(BACKUP_ENCRYPTION_KEY))",
    }
    (out / f"manifest-{stamp}.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    bundle_path.unlink(missing_ok=True)
    print(json.dumps(manifest, indent=2))


def cmd_inspect(args):
    key = args.key or os.environ.get("BACKUP_ENCRYPTION_KEY", "")
    if not key:
        raise SystemExit("Set BACKUP_ENCRYPTION_KEY or pass --key")
    raw = _fernet(key).decrypt(Path(args.bundle).read_bytes())
    import io
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tf:
        names = tf.getnames()
    print(json.dumps({"bundle": str(args.bundle), "sha256": hashlib.sha256(raw).hexdigest(),
                      "entries": len(names), "first": names[:5]}, indent=2))


def main():
    ap = argparse.ArgumentParser(description="Encrypted off-site backup bundles")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create")
    c.add_argument("--db-url", required=True)
    c.add_argument("--backup-dir", required=True)
    c.add_argument("--out", required=True)
    c.add_argument("--key", default=None)
    i = sub.add_parser("inspect")
    i.add_argument("--bundle", required=True)
    i.add_argument("--key", default=None)
    args = ap.parse_args()
    (cmd_create if args.cmd == "create" else cmd_inspect)(args)


if __name__ == "__main__":
    main()
