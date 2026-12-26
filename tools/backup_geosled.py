"""Create a restorable GeoSled backup (including local jobs, excluding caches).

Usage from any directory:
    python tools/backup_geosled.py                  # timestamped backup in ../geosled-backups
    python tools/backup_geosled.py --restore PATH   # inspect/copy old files back (explicit)

The backup copies source, docs/tests, data/jobs and the non-secret config, but not
logs (they can be open by the running server) and not caches/pyc. Run the
application from the separate copy for a rollback, or restore jobs with
--restore-jobs. Never overwrites the running data directory silently.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROJECTS = ROOT.parent


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _ignore(_dir, names):
    return {n for n in names if n in {"__pycache__", ".pytest_cache", "logs", "tmp"}
            or n.endswith((".pyc", ".pyo", ".log"))}


def create() -> Path:
    from importlib import util

    version = "unknown"
    try:
        text = (ROOT / "geosled" / "config.py").read_text(encoding="utf-8")
        for line in text.splitlines():
            if line.startswith("VERSION ="):
                version = line.split("=", 1)[1].strip().strip('"\'')
                break
    except Exception:
        pass
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    parent = PROJECTS / "geosled-backups"
    parent.mkdir(exist_ok=True)
    out = parent / f"geosled-{version}-{stamp}"
    out.mkdir()
    files = []
    for src in ROOT.rglob("*"):
        if not src.is_file():
            continue
        rel = src.relative_to(ROOT)
        if any(part in {"__pycache__", ".pytest_cache", "logs", "tmp"} for part in rel.parts):
            continue
        if src.suffix.lower() in {".pyc", ".pyo", ".log"}:
            continue
        dst = out / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        files.append({"path": str(rel).replace("\\", "/"), "sha256": sha256(dst), "size": dst.stat().st_size})
    manifest = {
        "version": version, "created": datetime.now().astimezone().isoformat(timespec="seconds"),
        "source": str(ROOT), "purpose": "restorable backup before GeoSled update",
        "files": len(files),
        "jobs": sorted(p.name for p in (ROOT / "data" / "jobs").iterdir() if p.is_dir()),
        "checksums": files,
    }
    (out / "backup-manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return out


def verify(backup: Path) -> dict:
    mpath = backup / "backup-manifest.json"
    if not mpath.is_file():
        raise SystemExit(f"Не найден манифест бэкапа: {mpath}")
    m = json.loads(mpath.read_text(encoding="utf-8"))
    bad = []
    # The snapshot folder may have a variable amount of outer folder nesting:
    # the manifest sits beside the files or one level above a "geosled" root.
    for rec in m.get("checksums", []):
        p = backup / rec["path"]
        if not p.is_file() and (backup / "geosled" / rec["path"]).is_file():
            p = backup / "geosled" / rec["path"]
        if not p.is_file() or sha256(p) != rec["sha256"]:
            bad.append(rec["path"])
    return {"ok": not bad, "files": len(m.get("checksums", [])), "bad": bad[:12], "jobs": m.get("jobs", [])}


def restore_jobs(backup: Path) -> int:
    source = backup / "data" / "jobs"
    target = ROOT / "data" / "jobs"
    if not source.is_dir():
        raise SystemExit(f"В бэкапе нет заданий: {source}")
    target.mkdir(parents=True, exist_ok=True)
    copied = 0
    for job in source.iterdir():
        if job.is_dir():
            dst = target / job.name
            if dst.exists():
                raise SystemExit(f"Проверка {job.name} уже есть в рабочей папке; restore-jobs не перезаписывает данные.")
            shutil.copytree(job, dst)
            copied += 1
    return copied


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="GeoSled backup/check utility")
    parser.add_argument("--verify", metavar="BACKUP", help="проверить контрольные суммы бэкапа")
    parser.add_argument("--restore-jobs", metavar="BACKUP", help="скопировать отсутствующие проверки из бэкапа (без перезаписи)")
    args = parser.parse_args(argv)
    if args.verify:
        print(json.dumps(verify(Path(args.verify)), ensure_ascii=False, indent=2))
        return 0
    if args.restore_jobs:
        n = restore_jobs(Path(args.restore_jobs))
        print(f"Восстановлено отсутствующих проверок: {n}")
        return 0
    out = create()
    print(str(out))
    print(json.dumps(verify(out), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
