#!/usr/bin/env python3
"""Finite, local-only operational checks; no daemon and no message transport.

  operations.py health --result R.json --log L --max-age-seconds 3600   result status=ok and fresh, non-empty log
  operations.py heartbeat --status H.json --disk-path P --min-free-bytes N
  operations.py notify --event E --details D    redacted JSON only (sent=false, transport=none)
  operations.py rotate --log COPY --max-bytes N --keep K --dry-run    plan only
A passing check is not evidence that a service is installed or that notification works.
"""
import argparse
import json
import re
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path


_SECRET_PATTERNS = [
    (re.compile(r"(?i)(token|api[_-]?key|password|passwd|secret|authorization)\s*[:=]\s*[^\s,;]+"), r"\1=[REDACTED]"),
    (re.compile(r"\b(?:100\.64|10|192\.168|172\.(?:1[6-9]|2\d|3[01]))(?:\.\d{1,3}){2}\b"), "[HOST-REDACTED]"),
]


def _read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8")), None
    except (OSError, ValueError) as exc:
        return None, str(exc)


def _result(healthy, checks, **extra):
    return {"healthy": bool(healthy), "checks": checks, **extra}


def check_project_health(result_path, log_path, max_age_seconds=3600, now=None):
    now = time.time() if now is None else now
    result, error = _read_json(result_path)
    checks = {"result_exists": Path(result_path).is_file(), "result_status_ok": isinstance(result, dict) and result.get("status") == "ok"}
    log = Path(log_path)
    checks["log_exists"] = log.is_file()
    checks["log_nonempty"] = log.is_file() and log.stat().st_size > 0
    checks["log_recent"] = log.is_file() and now - log.stat().st_mtime <= max_age_seconds
    if error:
        checks["result_parseable"] = False
    else:
        checks["result_parseable"] = isinstance(result, dict)
    return _result(all(checks.values()), checks, result=str(result_path), log=str(log_path), error=error)


def check_heartbeat(status_path, disk_path, min_free_bytes, now=None):
    status, error = _read_json(status_path)
    checks = {"status_exists": Path(status_path).is_file(), "status_parseable": isinstance(status, dict),
              "status_ok": isinstance(status, dict) and status.get("status") == "ok",
              "heartbeat_present": isinstance(status, dict) and bool(status.get("heartbeat"))}
    try:
        free = shutil.disk_usage(disk_path).free
        checks["disk_above_threshold"] = free >= min_free_bytes
    except OSError as exc:
        free, error = None, str(exc)
        checks["disk_above_threshold"] = False
    return _result(all(checks.values()), checks, status=str(status_path), disk_path=str(disk_path), free_bytes=free,
                   min_free_bytes=min_free_bytes, error=error)


def redact(text):
    value = str(text)
    for pattern, replacement in _SECRET_PATTERNS:
        value = pattern.sub(replacement, value)
    return value


def render_notification(event, details):
    return {"sent": False, "transport": "none", "event": redact(event), "details": redact(details),
            "generated_at": datetime.now(timezone.utc).isoformat()}


def rotation_plan(log_path, max_bytes, keep):
    path = Path(log_path)
    size = path.stat().st_size if path.is_file() else 0
    would_rotate = path.is_file() and size > max_bytes
    return {"path": str(path), "size_bytes": size, "max_bytes": max_bytes, "keep": keep,
            "would_rotate": would_rotate, "action": "dry-run-only", "rotated_names":
            [f"{path}.{index}" for index in range(keep, 0, -1)] if would_rotate else []}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    health = sub.add_parser("health")
    health.add_argument("--result", type=Path, required=True)
    health.add_argument("--log", type=Path, required=True)
    health.add_argument("--max-age-seconds", type=float, default=3600)
    heartbeat = sub.add_parser("heartbeat")
    heartbeat.add_argument("--status", type=Path, required=True)
    heartbeat.add_argument("--disk-path", type=Path, required=True)
    heartbeat.add_argument("--min-free-bytes", type=int, required=True)
    notify = sub.add_parser("notify")
    notify.add_argument("--event", required=True)
    notify.add_argument("--details", required=True)
    rotate = sub.add_parser("rotate")
    rotate.add_argument("--log", type=Path, required=True)
    rotate.add_argument("--max-bytes", type=int, required=True)
    rotate.add_argument("--keep", type=int, default=3)
    rotate.add_argument("--dry-run", action="store_true", required=True)
    args = parser.parse_args(argv)
    if args.command == "health":
        output = check_project_health(args.result, args.log, args.max_age_seconds)
    elif args.command == "heartbeat":
        output = check_heartbeat(args.status, args.disk_path, args.min_free_bytes)
    elif args.command == "notify":
        output = render_notification(args.event, args.details)
    else:
        output = rotation_plan(args.log, args.max_bytes, args.keep)
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0 if output.get("healthy", True) else 1


if __name__ == "__main__":
    raise SystemExit(main())
