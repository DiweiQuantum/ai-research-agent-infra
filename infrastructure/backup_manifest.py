#!/usr/bin/env python3
"""Create and verify a local, manifest-backed backup without secrets."""
import argparse
import hashlib
import json
import shutil
import subprocess
from pathlib import Path


EXCLUDED_NAMES = {".env", ".env.local", "state.db", "chat.db", ".DS_Store"}
EXCLUDED_PARTS = {".git", "__pycache__", ".cache", "cache", "sessions", "logs"}
SECRET_SUFFIXES = (".key", ".pem", ".p12", ".pfx")


def excluded(relative):
    parts = set(relative.parts)
    name = relative.name.lower()
    return bool(parts & EXCLUDED_PARTS) or name in EXCLUDED_NAMES or name.endswith(SECRET_SUFFIXES) or any(
        marker in name for marker in ("secret", "credential", "token", "password")
    )


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _files(root, tracked_only=False):
    root = Path(root).resolve()
    if tracked_only:
        output = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], check=True, capture_output=True)
        candidates = [root / item for item in output.stdout.decode().split("\0") if item]
    else:
        candidates = [path for path in root.rglob("*") if path.is_file()]
    return sorted(path for path in candidates if path.is_file() and not excluded(path.relative_to(root)))


def build_manifest(source, destination, tracked_only=False):
    source, destination = Path(source).resolve(), Path(destination).resolve()
    destination.mkdir(parents=True, exist_ok=False)
    entries = []
    for source_file in _files(source, tracked_only):
        relative = source_file.relative_to(source)
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source_file, target)
        entries.append({"path": relative.as_posix(), "size": source_file.stat().st_size, "sha256": sha256(source_file)})
    manifest = {"schema_version": 1, "source_root": str(source), "tracked_only": tracked_only, "files": entries}
    (destination / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def restore_from_manifest(backup, destination, manifest=None):
    backup, destination = Path(backup).resolve(), Path(destination).resolve()
    if destination.exists():
        raise FileExistsError("restore destination must not already exist")
    destination.mkdir(parents=True)
    manifest = manifest or json.loads((backup / "manifest.json").read_text(encoding="utf-8"))
    verified = True
    for entry in manifest["files"]:
        source = backup / entry["path"]
        target = destination / entry["path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        verified = verified and target.stat().st_size == entry["size"] and sha256(target) == entry["sha256"]
    return {"verified": verified, "file_count": len(manifest["files"]), "destination": str(destination)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--destination", type=Path, required=True)
    parser.add_argument("--tracked-only", action="store_true")
    args = parser.parse_args(argv)
    manifest = build_manifest(args.source, args.destination, args.tracked_only)
    print(json.dumps({"destination": str(args.destination), "file_count": len(manifest["files"]),
                      "manifest": str(args.destination / 'manifest.json')}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
