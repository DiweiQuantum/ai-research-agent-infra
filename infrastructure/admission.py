#!/usr/bin/env python3
"""Admission checks a Director runs before acting. Each prints one JSON verdict (exit 0).

Rules that used to be prose in DIRECTOR_BRIEFs live here, so an agent obeys a verdict
instead of re-deriving a rule from text:

  admission.py action --kind KIND [--resource NAME] [--infra --runs-today N --infra-runs-today M --reversion K]
      needs_user from director_gates.json (unknown kind fails closed); resource gates and
      budgets from gates_state.<project>.json; returns the gate's conditions to pass on, and
      `report` when the kind is decided by the commander but must be reported to supervisors.
  admission.py newrun --line FWD --topic Name --date YYYYMMDD [--version N] [--attempt K]
      canonical run_key, run_dir, attempt, done-criterion.
  admission.py retry RUN_KEY [--runs-root DIR]
      same run_key, next attempt (a run that "completed" without its artefacts is retried, never re-keyed).
  admission.py lock RUN_DIR
      the only concurrency check: in flight iff RUN_DIR/.lock exists.
  admission.py pkg NAME
      installed version via importlib.metadata (modules need not define __version__).
  admission.py block --check lock:RUN_DIR|pkg:NAME --owner WHO --notified WHERE
      a BLOCK is valid only if a named check currently FAILS and an owner and a sent
      notification are given. Demands that cannot be run as a check (proofs of absence,
      cloud readback, ACKs) can never justify a BLOCK: proceed and record the risk.

--gates (default: director_gates.json beside this file, the single source shared with
director.py); --state-dir (default: director_state/ beside this file) holds
gates_state.<project>.json; --project defaults to project-a. Standard library only.
"""
import argparse
import importlib.metadata
import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
LINES = {"DAT", "STR", "MEC", "FWD", "PRS", "CT", "SG", "PAP", "INFRA"}
PREFIX = {"project-a": "PRJA", "project-b": "PRJB", "project-c": "PRJC"}
PROFILE = {"project-a": "prja", "project-b": "project-b"}   # Hermes profile; anything else runs in "default"
KEY = re.compile(r"^(?P<prefix>[A-Z]+)-(?P<line>[A-Z]+)-(?P<topic>[A-Za-z0-9]+)-(?P<date>\d{8})-v(?P<version>\d+)$")


def _load(state_dir, name):
    with open(os.path.join(state_dir, name), encoding="utf-8") as fh:
        return json.load(fh)


GATES = os.path.join(HERE, "director_gates.json")


def action(state_dir, project, kind, resource=None, infra=False, runs_today=0, infra_runs_today=0, reversion=1,
           gates_path=GATES):
    with open(gates_path, encoding="utf-8") as fh:
        gates = json.load(fh)["kinds"]
    gs = _load(state_dir, f"gates_state.{project}.json")
    out = {"kind": kind, "allowed": True, "needs_user": False, "reasons": []}
    g = gates.get(kind)
    if g is None or g["needs_user"]:
        out.update(allowed=False, needs_user=True)
        out["reasons"].append(g["reason"] if g else "unknown kind: fail closed, ask the user")
    if g and g.get("report"):
        out["report"] = {"audience": g.get("audience", "supervisor"),
                         "how": "director.py report --project P --kind K --summary S after acting"}
    if resource:
        r = gs["resource_gates"].get(resource)
        if r is None or not r.get("open"):
            out.update(allowed=False, needs_user=True)
            out["reasons"].append(f"resource gate {resource} is closed")
        else:
            out["conditions"] = {k: r[k] for k in ("mode", "conditions", "excluded") if k in r}
    if infra:
        b = gs["budgets"]
        share = (infra_runs_today + 1) / (runs_today + 1)
        if share > b["infra_share_of_runs_per_day_max"]:
            out["allowed"] = False
            out["reasons"].append(f"infra share would be {share:.0%} > {b['infra_share_of_runs_per_day_max']:.0%}: defer to tomorrow")
        if reversion > b["infra_reversions_max_without_user"]:
            out.update(allowed=False, needs_user=True)
            out["reasons"].append("re-versioned more than the limit: needs a user decision")
    return out


def newrun(project, line, topic, date, version=1, attempt=1):
    line = line.upper()
    if line not in LINES:
        return {"error": f"unknown line {line}; one of {sorted(LINES)}"}
    if not re.fullmatch(r"[A-Za-z0-9]+", topic) or not re.fullmatch(r"\d{8}", date):
        return {"error": "topic must be alphanumeric CamelCase; date YYYYMMDD"}
    key = f"{PREFIX.get(project, project.upper())}-{line}-{topic}-{date}-v{version}"
    return _spec(project, line, key, attempt)


def _spec(project, line, key, attempt):
    return {"run_key": key, "attempt": attempt, "project": project, "profile": PROFILE.get(project, "default"),
            "run_dir": f"projects/{project}/runs/{line}/{key}/a{attempt:02d}",
            "done_when": "result.json and SHA256SUMS in run_dir hash-match (delivery_check PASSED)"}


def retry(project, run_key, runs_root=None):
    """Next attempt of an existing run: same run_key, attempt = highest aNN found + 1 (never a new key)."""
    m = KEY.match(run_key or "")
    if not m:
        return {"error": f"not a run key: {run_key!r}"}
    line = m.group("line")
    last = 0
    if runs_root:
        d = os.path.join(runs_root, line, run_key)
        if os.path.isdir(d):
            last = max([int(n[1:]) for n in os.listdir(d) if re.fullmatch(r"a\d+", n)] or [0])
    return {**_spec(project, line, run_key, max(last, 1) + 1 if last else 2),
            "note": "Hermes 'completed' without result.json+SHA256SUMS is not done; retry the same key, next attempt"}


def lock(run_dir):
    return {"run_dir": run_dir, "in_flight": os.path.exists(os.path.join(run_dir, ".lock"))}


def pkg(name):
    try:
        return {"package": name, "installed": True, "version": importlib.metadata.version(name)}
    except importlib.metadata.PackageNotFoundError:
        return {"package": name, "installed": False, "version": None}


def run_check(check):
    """Run a named check; returns (failed, detail). Unknown checks cannot fail, so cannot block."""
    kind, _, arg = (check or "").partition(":")
    if kind == "lock" and arg:
        r = lock(arg)
        return r["in_flight"], r
    if kind == "pkg" and arg:
        r = pkg(arg)
        return not r["installed"], r
    return False, {"error": f"not a runnable check: {check!r}; use lock:RUN_DIR or pkg:NAME"}


def block(check, owner, notified):
    failed, detail = run_check(check)
    missing = [k for k, v in (("owner", owner), ("notified", notified)) if not v]
    valid = failed and not missing
    return {"block_valid": valid, "check_failed": failed, "check": detail, "missing": missing,
            "do_instead": None if valid else "proceed with the reversible work and record the risk"}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--gates", default=GATES)
    ap.add_argument("--state-dir", default=os.path.join(HERE, "director_state"))
    ap.add_argument("--project", default="project-a")
    sub = ap.add_subparsers(dest="cmd", required=True)
    pa = sub.add_parser("action")
    pa.add_argument("--kind", required=True); pa.add_argument("--resource")
    pa.add_argument("--infra", action="store_true"); pa.add_argument("--runs-today", type=int, default=0)
    pa.add_argument("--infra-runs-today", type=int, default=0); pa.add_argument("--reversion", type=int, default=1)
    pn = sub.add_parser("newrun")
    pn.add_argument("--line", required=True); pn.add_argument("--topic", required=True); pn.add_argument("--date", required=True)
    pn.add_argument("--version", type=int, default=1); pn.add_argument("--attempt", type=int, default=1)
    pr = sub.add_parser("retry"); pr.add_argument("run_key"); pr.add_argument("--runs-root")
    sub.add_parser("lock").add_argument("run_dir")
    sub.add_parser("pkg").add_argument("name")
    pb = sub.add_parser("block")
    pb.add_argument("--check"); pb.add_argument("--owner"); pb.add_argument("--notified")
    a = ap.parse_args(argv)
    if a.cmd == "action":
        out = action(a.state_dir, a.project, a.kind, a.resource, a.infra, a.runs_today, a.infra_runs_today, a.reversion, a.gates)
    elif a.cmd == "newrun":
        out = newrun(a.project, a.line, a.topic, a.date, a.version, a.attempt)
    elif a.cmd == "retry":
        out = retry(a.project, a.run_key, a.runs_root)
    elif a.cmd == "lock":
        out = lock(a.run_dir)
    elif a.cmd == "pkg":
        out = pkg(a.name)
    else:
        out = block(a.check, a.owner, a.notified)
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
