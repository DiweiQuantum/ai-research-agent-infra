#!/usr/bin/env python3
"""Delivery checker: a run is PASSED only if its artifacts exist and hash-match.

Fixes the recurring "completed with progress text but no artifact" failure.
A run directory passes only when all of these hold:

1. The result JSON exists, is a regular file (not a symlink), and parses as a
   JSON object. If it carries a ``status`` field, that status is not a failure
   value (error/failed/timeout/...). With ``task_id`` given, it must match.
2. ``SHA256SUMS`` exists, every line is ``<64 hex>  <relative path>``
   (``sha256sum`` format, text or ``*`` binary marker), paths stay inside the
   run directory, there are no duplicates, and it does not list itself.
3. Every listed file exists as a regular file and its SHA-256 matches.
4. The result JSON and every ``--require`` path are listed in SHA256SUMS.

Anything else is FAILED, with every reason recorded. Files present but not
listed are reported as warnings, not failures. Standard library only; no
network, no shell execution. Exit codes: 0 all PASSED, 1 any FAILED, 2 usage.
"""
import argparse
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

PASSED = 'PASSED'
FAILED = 'FAILED'
SUMS_NAME = 'SHA256SUMS'
VERDICT_NAME = 'DELIVERY_VERDICT.json'
FAILURE_STATUSES = {'error', 'failed', 'failure', 'timeout', 'rejected',
                    'cancelled', 'canceled', 'aborted', 'abstain', 'blocked'}
_LINE = re.compile(r'^([0-9a-fA-F]{64}) [ *](.+)$')
_IGNORED = {SUMS_NAME, VERDICT_NAME, '.DS_Store'}


def _now():
    return datetime.now(timezone.utc).isoformat()


def sha256_file(path, chunk=1 << 20):
    h = hashlib.sha256()
    with open(path, 'rb') as handle:
        for block in iter(lambda: handle.read(chunk), b''):
            h.update(block)
    return h.hexdigest()


def _safe_relpath(raw):
    """Return a normalised relative POSIX path, or None if it escapes the run dir."""
    text = raw.replace('\\', '/')
    if text.startswith('./'):
        text = text[2:]
    p = PurePosixPath(text)
    if not text or p.is_absolute() or re.match(r'^[A-Za-z]:', text) or '..' in p.parts:
        return None
    return str(p)


def parse_sums(text):
    """Parse SHA256SUMS text -> (entries {relpath: hex}, errors [str])."""
    entries, errors = {}, []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        match = _LINE.match(line.rstrip('\r'))
        if not match:
            errors.append(f'{SUMS_NAME} line {number} malformed')
            continue
        rel = _safe_relpath(match.group(2))
        if rel is None:
            errors.append(f'{SUMS_NAME} line {number} path escapes run dir: {match.group(2)!r}')
        elif rel in entries:
            errors.append(f'{SUMS_NAME} line {number} duplicate entry: {rel}')
        elif rel == SUMS_NAME:
            errors.append(f'{SUMS_NAME} must not list itself')
        else:
            entries[rel] = match.group(1).lower()
    return entries, errors


def _inside(root, path):
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def verify_run(run_dir, result_name='result.json', task_id=None, require=()):
    """Check one run directory; return a verdict dict (never raises on bad runs)."""
    root = Path(run_dir)
    errors, warnings, verified = [], [], []
    verdict = dict(run_dir=str(root), verdict=FAILED, checked_at=_now(),
                   result=result_name, result_sha256=None, task_id=task_id,
                   verified_files=verified, errors=errors, warnings=warnings)
    if not root.is_dir():
        errors.append('run directory missing')
        return verdict

    result_rel = _safe_relpath(result_name)
    if result_rel is None:
        errors.append(f'result path escapes run dir: {result_name!r}')
    else:
        result_path = root / result_rel
        if result_path.is_symlink() or not result_path.is_file():
            errors.append(f'result JSON missing or not a regular file: {result_rel}')
        else:
            try:
                data = json.loads(result_path.read_text(encoding='utf-8'))
            except (OSError, UnicodeDecodeError, ValueError) as exc:
                errors.append(f'result JSON unreadable: {exc.__class__.__name__}: {exc}')
            else:
                if not isinstance(data, dict):
                    errors.append('result JSON is not an object')
                else:
                    status = data.get('status')
                    if isinstance(status, str) and status.strip().lower() in FAILURE_STATUSES:
                        errors.append(f'result reports failure status: {status}')
                    if task_id is not None and data.get('task_id') != task_id:
                        errors.append(f'result task_id mismatch: {data.get("task_id")!r} != {task_id!r}')

    sums_path = root / SUMS_NAME
    entries = {}
    if sums_path.is_symlink() or not sums_path.is_file():
        errors.append(f'{SUMS_NAME} missing or not a regular file')
    else:
        try:
            entries, parse_errors = parse_sums(sums_path.read_text(encoding='utf-8'))
        except (OSError, UnicodeDecodeError) as exc:
            parse_errors = [f'{SUMS_NAME} unreadable: {exc}']
        errors.extend(parse_errors)
        if not entries and not parse_errors:
            errors.append(f'{SUMS_NAME} is empty')
        for rel, expected in sorted(entries.items()):
            path = root / rel
            if path.is_symlink() or not path.is_file() or not _inside(root, path):
                errors.append(f'listed file missing or not a regular file: {rel}')
                continue
            actual = sha256_file(path)
            if actual != expected:
                errors.append(f'checksum mismatch: {rel}')
            else:
                verified.append(rel)
                if rel == result_rel:
                    verdict['result_sha256'] = actual
        listed_required = ([result_rel] if result_rel else []) + [
            _safe_relpath(r) or r for r in require]
        for rel in listed_required:
            if rel not in entries:
                errors.append(f'required artifact not listed in {SUMS_NAME}: {rel}')
        unlisted = sorted(
            str(p.relative_to(root).as_posix()) for p in root.rglob('*')
            if p.is_file() and p.name not in _IGNORED
            and str(p.relative_to(root).as_posix()) not in entries)
        if unlisted:
            warnings.append('files not covered by %s: %s' % (SUMS_NAME, ', '.join(unlisted[:20])))

    for rel in require:
        safe = _safe_relpath(rel)
        if safe is None:
            errors.append(f'required path escapes run dir: {rel!r}')
        elif not (root / safe).is_file():
            errors.append(f'required artifact missing: {safe}')

    if not errors:
        verdict['verdict'] = PASSED
    return verdict


def write_sums(run_dir, files):
    """Producer helper: write SHA256SUMS for the given relative paths."""
    root = Path(run_dir)
    lines = []
    for rel in files:
        safe = _safe_relpath(str(rel))
        if safe is None or safe == SUMS_NAME:
            raise ValueError(f'invalid path for {SUMS_NAME}: {rel!r}')
        lines.append(f'{sha256_file(root / safe)}  {safe}\n')
    _atomic_write(root / SUMS_NAME, ''.join(lines))


def _atomic_write(path, text):
    temp = path.with_name(f'{path.name}.{os.getpid()}.tmp')
    temp.write_text(text, encoding='utf-8')
    temp.replace(path)


def record_verdict(verdict, status_file=None):
    """Write DELIVERY_VERDICT.json into the run dir; optionally stamp a status JSON.

    A status file's own claim is preserved under ``reported_status``; its
    ``status`` becomes the delivery verdict, so "completed" without artifacts
    reads FAILED downstream.
    """
    root = Path(verdict['run_dir'])
    if root.is_dir():
        _atomic_write(root / VERDICT_NAME, json.dumps(verdict, indent=2) + '\n')
    if status_file:
        path = Path(status_file)
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
            if not isinstance(data, dict):
                raise ValueError('not an object')
        except (OSError, ValueError):
            data = {}
        if 'reported_status' not in data and 'status' in data:
            data['reported_status'] = data['status']
        data['status'] = verdict['verdict']
        data['delivery_errors'] = verdict['errors']
        data['delivery_checked_at'] = verdict['checked_at']
        _atomic_write(path, json.dumps(data, indent=2) + '\n')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('run_dirs', nargs='+', help='run directories to verify')
    parser.add_argument('--result', default='result.json',
                        help='result JSON path relative to each run dir (default result.json)')
    parser.add_argument('--task-id', help='expected task_id inside the result JSON (single run only)')
    parser.add_argument('--require', action='append', default=[],
                        help='extra artifact that must exist and be listed (repeatable)')
    parser.add_argument('--record', action='store_true',
                        help=f'write {VERDICT_NAME} into each run dir')
    parser.add_argument('--status-file', help='status JSON to stamp with the verdict (single run only)')
    args = parser.parse_args(argv)
    if (args.task_id or args.status_file) and len(args.run_dirs) != 1:
        parser.error('--task-id and --status-file need exactly one run dir')

    verdicts = [verify_run(d, args.result, args.task_id, args.require) for d in args.run_dirs]
    if args.record or args.status_file:
        for v in verdicts:
            record_verdict(v, args.status_file)
    print(json.dumps(verdicts[0] if len(verdicts) == 1 else verdicts, indent=2))
    return 0 if all(v['verdict'] == PASSED for v in verdicts) else 1


if __name__ == '__main__':
    sys.exit(main())
