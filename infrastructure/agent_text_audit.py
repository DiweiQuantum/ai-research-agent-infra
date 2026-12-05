#!/usr/bin/env python3
"""Audit agent-facing prose: inventory it, flag stale and contradictory text, budget the boot set.

Agents (Directors, Hermes, coding sessions) read Markdown rules on every firing. This tool
measures that text and fails CI when it drifts, so rules live in code instead of prose.

  agent_text_audit.py inventory ROOT [--json]
      Every .md under ROOT (archives skipped): bytes, family, timestamp, whether a newer
      version of the same family exists (superseded = archive candidate).
  agent_text_audit.py classify FILE...
      Each rule-like line labelled restates_code / enforceable / judgment, with counts.
  agent_text_audit.py lint PROJECT_DIR --boot BOOT.json [--gates-state gates_state.json]
      Fails (exit 1) when: the boot set exceeds its byte budget; a boot-set file has a newer
      version of its family; a boot-set file contradicts gates_state.json (a gate named as
      closed that is open, or the reverse).

BOOT.json: {"max_bytes": 12000, "files": ["00_START_HERE.md", "newest:_infra/DIRECTOR_BRIEF_*.md"]}
gates_state.json: {"resource_gates": {"pc_gpu": {"open": true, "aliases": ["PC/GPU", "GPU"]}, ...}}
Standard library only.
"""
import argparse
import fnmatch
import json
import os
import re
import sys

SKIP_DIRS = {"_archive", "archive", "archives", "backups", "blobs", ".git", "node_modules", "__pycache__"}
TS = re.compile(r"[_-]?(\d{8})[-_]?(\d{4})?")


def family_of(name):
    """'DIRECTOR_BRIEF_20261205-1700.md' -> ('DIRECTOR_BRIEF', '202612051700'); undated -> (stem, '')."""
    stem = name[:-3] if name.endswith(".md") else name
    m = TS.search(stem)
    if not m:
        return stem, ""
    return stem[:m.start()].rstrip("_-") or stem, m.group(1) + (m.group(2) or "0000")


def inventory(root):
    rows = []
    for d, dirs, files in os.walk(root):
        dirs[:] = sorted(x for x in dirs if x not in SKIP_DIRS and not x.startswith("."))
        for f in sorted(files):
            if not f.endswith(".md"):
                continue
            p = os.path.join(d, f)
            fam, ts = family_of(f)
            rows.append({"path": os.path.relpath(p, root), "bytes": os.path.getsize(p),
                         "family": os.path.join(os.path.relpath(d, root), fam), "ts": ts})
    newest = {}
    for r in rows:
        if r["ts"]:
            newest[r["family"]] = max(newest.get(r["family"], ""), r["ts"])
    for r in rows:
        r["superseded"] = bool(r["ts"]) and r["ts"] < newest[r["family"]]
    return rows


GATE_WORDS = re.compile(r"lab|spend|money|publish|delet|main (research )?line|finali[sz]|production|equipment", re.I)
MECHANICAL = re.compile(
    r"sha256|result\.json|\.lock\b|run[_ ]key|\bregex\b|__version__|importlib|timestamp|YYYY|"
    r"\bnever edit\b|newest .* wins|max(imum)? \d|<= ?\d|≤ ?\d|\d+ ?(k|KB|tokens|rounds|times|%)|"
    r"must (exist|be|have)|required field|exit code|schema|hash|哈希|时间戳|退出码|结果文件|状态 ?JSON|凭据|API ?Key|Token", re.I)
RULE = re.compile(r"\b(must|never|only|always|required|do not|don't|forbidden|shall)\b|不得|必须|禁止|只有|仅|应当?|不要|绝不|一律", re.I)


def classify_line(line):
    """Label one rule-like line, or None if it is not a rule."""
    s = line.strip()
    if not s or not RULE.search(s):
        return None
    if len(GATE_WORDS.findall(s)) >= 3:
        return "restates_code"      # gate list: director_gates.json is the source
    if MECHANICAL.search(s):
        return "enforceable"        # belongs in a lint, test, schema or typed API
    return "judgment"


def classify(paths):
    out = {}
    for p in paths:
        counts = {"restates_code": 0, "enforceable": 0, "judgment": 0}
        bytes_by = dict(counts)
        lines = []
        with open(p, encoding="utf-8", errors="replace") as fh:
            for i, line in enumerate(fh, 1):
                c = classify_line(line)
                if c:
                    counts[c] += 1
                    bytes_by[c] += len(line.encode())
                    lines.append({"line": i, "class": c})
        out[p] = {"counts": counts, "bytes": bytes_by, "lines": lines}
    return out


def resolve_boot(project_dir, boot):
    """Expand BOOT.json entries; 'newest:GLOB' picks the newest timestamped match."""
    files = []
    for entry in boot["files"]:
        newest = entry.startswith("newest:")
        pattern = entry[len("newest:"):] if newest else entry
        d, g = os.path.split(pattern)
        base = os.path.join(project_dir, d)
        matches = sorted(f for f in os.listdir(base) if fnmatch.fnmatch(f, g)) if os.path.isdir(base) else []
        if newest and matches:
            matches = [max(matches, key=lambda f: family_of(f)[1])]
        files += [os.path.join(d, f) for f in matches]
    return files


STATE_WORD = re.compile(r"\b(?P<closed>closed|paused)\b|(?P<closed_zh>关闭|暂停)|\b(?P<open>open|opened|allowed)\b|(?P<open_zh>开放|已允许)", re.I)
WINDOW = 60


def _nearest_state(line, start, end):
    """'open'/'closed' for the state word nearest to the alias span, within WINDOW chars."""
    best = None
    for m in STATE_WORD.finditer(line):
        dist = m.start() - end if m.start() >= end else start - m.end()
        if dist < 0 or dist > WINDOW:
            continue
        state = "closed" if (m.group("closed") or m.group("closed_zh")) else "open"
        if best is None or dist < best[0]:
            best = (dist, state)
    return best[1] if best else None


def contradictions(path, text, gates_state):
    """Lines that call a resource gate open/closed against gates_state.json."""
    found = []
    for name, g in gates_state.get("resource_gates", {}).items():
        aliases = g.get("aliases") or [name]
        alias_re = re.compile("|".join(re.escape(a) for a in aliases), re.I)
        truth = "open" if g.get("open") else "closed"
        for i, line in enumerate(text.splitlines(), 1):
            for m in alias_re.finditer(line):
                said = _nearest_state(line, m.start(), m.end())
                if said and said != truth:
                    found.append({"path": path, "line": i, "gate": name, "state": truth, "text_says": said})
                    break
    return found


def lint(project_dir, boot, gates_state=None):
    errors = []
    files = resolve_boot(project_dir, boot)
    total = sum(os.path.getsize(os.path.join(project_dir, f)) for f in files)
    if total > boot["max_bytes"]:
        errors.append({"rule": "boot_budget", "bytes": total, "max_bytes": boot["max_bytes"], "files": files})
    rows = {r["path"]: r for r in inventory(project_dir)}
    for f in files:
        r = rows.get(os.path.normpath(f))
        if r and r["superseded"]:
            errors.append({"rule": "stale_in_boot_set", "path": f})
        if gates_state:
            with open(os.path.join(project_dir, f), encoding="utf-8", errors="replace") as fh:
                for c in contradictions(f, fh.read(), gates_state):
                    errors.append({"rule": "contradicts_gates_state", **c})
    return {"ok": not errors, "boot_bytes": total, "boot_files": files, "errors": errors}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    pi = sub.add_parser("inventory"); pi.add_argument("root"); pi.add_argument("--json", action="store_true")
    pc = sub.add_parser("classify"); pc.add_argument("files", nargs="+")
    pl = sub.add_parser("lint"); pl.add_argument("project_dir"); pl.add_argument("--boot", required=True)
    pl.add_argument("--gates-state")
    a = ap.parse_args(argv)
    if a.cmd == "inventory":
        rows = inventory(a.root)
        if a.json:
            print(json.dumps(rows, indent=1))
        else:
            live = [r for r in rows if not r["superseded"]]
            print(f"files={len(rows)} bytes={sum(r['bytes'] for r in rows)} "
                  f"superseded={len(rows) - len(live)} superseded_bytes={sum(r['bytes'] for r in rows if r['superseded'])}")
        return 0
    if a.cmd == "classify":
        print(json.dumps({p: {"counts": v["counts"], "bytes": v["bytes"]} for p, v in classify(a.files).items()}, indent=1))
        return 0
    with open(a.boot, encoding="utf-8") as fh:
        boot = json.load(fh)
    gs = None
    if a.gates_state:
        with open(a.gates_state, encoding="utf-8") as fh:
            gs = json.load(fh)
    res = lint(a.project_dir, boot, gs)
    print(json.dumps(res, indent=1, ensure_ascii=False))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
