#!/usr/bin/env python3
"""Fail if a tracked file exceeds the size limit and is not allowlisted.

Large data belongs in Dropbox with a hash manifest under data-manifests/
(see docs/STORAGE_POLICY.md). Allowlist: one repo-relative path per line in
.large-files-allowlist ('#' comments allowed).
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

DEFAULT_LIMIT = 1_000_000


def tracked_files(repo: Path) -> list[str]:
    out = subprocess.run(["git", "ls-files", "-z"], cwd=repo, check=True, capture_output=True).stdout
    return [p for p in out.decode().split("\0") if p]


def read_allowlist(path: Path) -> set[str]:
    if not path.is_file():
        return set()
    return {ln.strip() for ln in path.read_text().splitlines() if ln.strip() and not ln.lstrip().startswith("#")}


def oversized(repo: Path, files: list[str], limit: int, allow: set[str]) -> list[tuple[str, int]]:
    hits = []
    for f in files:
        p = repo / f
        if p.is_file() and not p.is_symlink():
            size = p.stat().st_size
            if size > limit and f not in allow:
                hits.append((f, size))
    return hits


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo", type=Path, default=Path("."))
    ap.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    a = ap.parse_args(argv)
    hits = oversized(a.repo, tracked_files(a.repo), a.limit, read_allowlist(a.repo / ".large-files-allowlist"))
    for f, size in hits:
        print(f"TOO LARGE {size} B > {a.limit} B: {f} (move to Dropbox + data-manifests/, or allowlist)", file=sys.stderr)
    print("FAILED" if hits else "PASSED")
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
