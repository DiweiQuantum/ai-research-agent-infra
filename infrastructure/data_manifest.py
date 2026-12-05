#!/usr/bin/env python3
"""Hash manifests for data that lives in Dropbox, not git (stdlib only).

A manifest (schema aiw-data-manifest/v1) pins files under the Dropbox
AI-Workspace root by sha256 so git can reference data without holding it.

  build  ROOT FILE... --out M.json [--license L] [--role input|fixture|output]
  verify ROOT M.json        # re-hash every entry; exit 1 on any mismatch/missing
  check  M.json...          # schema-only check, no data needed (used in CI)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path, PurePosixPath

SCHEMA = "aiw-data-manifest/v1"
ROLES = {"input", "fixture", "output"}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def schema_errors(doc: object) -> list[str]:
    errs: list[str] = []
    if not isinstance(doc, dict):
        return ["manifest is not an object"]
    if doc.get("schema") != SCHEMA:
        errs.append(f"schema must be {SCHEMA!r}")
    entries = doc.get("entries")
    if not isinstance(entries, list) or not entries:
        return errs + ["entries must be a non-empty list"]
    seen: set[str] = set()
    for i, e in enumerate(entries):
        where = f"entries[{i}]"
        if not isinstance(e, dict):
            errs.append(f"{where} is not an object")
            continue
        p = e.get("path")
        if not isinstance(p, str) or not p:
            errs.append(f"{where}.path missing")
        else:
            pp = PurePosixPath(p)
            if pp.is_absolute() or ".." in pp.parts or "\\" in p:
                errs.append(f"{where}.path must be relative POSIX without '..': {p}")
            if p in seen:
                errs.append(f"{where}.path duplicated: {p}")
            seen.add(p)
        s = e.get("sha256")
        if not (isinstance(s, str) and len(s) == 64 and all(c in "0123456789abcdef" for c in s)):
            errs.append(f"{where}.sha256 must be 64 lowercase hex chars")
        b = e.get("bytes")
        if not (isinstance(b, int) and not isinstance(b, bool) and b >= 0):
            errs.append(f"{where}.bytes must be a non-negative integer")
        if e.get("role") not in ROLES:
            errs.append(f"{where}.role must be one of {sorted(ROLES)}")
        if not isinstance(e.get("license"), str) or not e.get("license"):
            errs.append(f"{where}.license missing")
    return errs


def build(root: Path, files: list[str], license_: str, role: str) -> dict:
    root = root.resolve()
    entries = []
    for f in files:
        p = Path(f)
        p = (p if p.is_absolute() else root / p).resolve()
        rel = p.relative_to(root).as_posix()
        entries.append({"path": rel, "sha256": sha256_file(p), "bytes": p.stat().st_size,
                        "license": license_, "role": role})
    entries.sort(key=lambda e: e["path"])
    return {"schema": SCHEMA, "root": "Dropbox:/AI-Workspace", "entries": entries}


def verify(root: Path, doc: dict) -> list[str]:
    problems = schema_errors(doc)
    if problems:
        return problems
    for e in doc["entries"]:
        p = root / e["path"]
        if not p.is_file():
            problems.append(f"MISSING {e['path']}")
        elif p.stat().st_size != e["bytes"]:
            problems.append(f"SIZE {e['path']}: {p.stat().st_size} != {e['bytes']}")
        elif sha256_file(p) != e["sha256"]:
            problems.append(f"HASH {e['path']}")
    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build"); b.add_argument("root", type=Path); b.add_argument("files", nargs="+")
    b.add_argument("--out", type=Path, required=True); b.add_argument("--license", default="unspecified")
    b.add_argument("--role", default="input", choices=sorted(ROLES))
    v = sub.add_parser("verify"); v.add_argument("root", type=Path); v.add_argument("manifest", type=Path)
    c = sub.add_parser("check"); c.add_argument("manifests", nargs="+", type=Path)
    a = ap.parse_args(argv)
    if a.cmd == "build":
        doc = build(a.root, a.files, a.license, a.role)
        a.out.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n")
        print(f"wrote {a.out} ({len(doc['entries'])} entries)")
        return 0
    if a.cmd == "verify":
        problems = verify(a.root, json.loads(a.manifest.read_text()))
    else:
        problems = []
        for m in a.manifests:
            try:
                problems += [f"{m}: {e}" for e in schema_errors(json.loads(m.read_text()))]
            except json.JSONDecodeError as exc:
                problems.append(f"{m}: invalid JSON: {exc}")
    for p in problems:
        print(p, file=sys.stderr)
    print("FAILED" if problems else "PASSED")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
