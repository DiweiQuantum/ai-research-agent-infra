#!/usr/bin/env python3
import argparse
import math
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

# Staged copies put the shared runtime alongside this file.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from task_runtime import TaskRecord, run_bounded, validate_result


def log(path, name, attempt, status, exit_code):
    timestamp = datetime.now(timezone.utc).isoformat()
    with path.open('a', encoding='utf-8') as handle:
        handle.write(f'{timestamp} job={name} attempt={attempt} status={status} exit={exit_code}\n')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--name', required=True)
    parser.add_argument('--timeout', type=float, default=300)
    parser.add_argument('--retries', type=int, default=0)
    parser.add_argument('--log', type=Path, required=True)
    parser.add_argument('--task-id')
    parser.add_argument('--status', type=Path)
    parser.add_argument('--result', type=Path)
    parser.add_argument('--request', type=Path, help='write a request snapshot; enables strict JSON results')
    parser.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error('--timeout must be finite and positive')
    if args.retries < 0:
        parser.error('--retries must not be negative')
    if args.command and args.command[0] == '--':
        args.command.pop(0)
    if not args.command:
        parser.error('a command is required after --')
    if (args.status or args.request) and (not args.task_id or not args.result or not args.status):
        parser.error('--status/--request require --task-id, --status and --result')
    record = None
    if args.status:
        try:
            record = TaskRecord(args.task_id, args.status, args.result, args.log, 'run_job.py', args.request)
            # Never serialize command arguments: they can contain sensitive data.
            record.begin('unix-project', Path(args.command[0]).name, args.timeout, args.retries)
        except (OSError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
        if record.stale():
            state = 'rejected' if args.request else 'error'
            record.transition(state, 1, error='result path already exists; use a fresh task_id')
            return 1
    args.log.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(1, args.retries + 2):
        error, result_hash = None, None
        if record:
            if record.stale():
                record.transition('error', 1, attempt, 'prior attempt produced a result; retry refused')
                return 1
            record.transition('running', attempt=attempt)
        try:
            exit_code = run_bounded(args.command, args.timeout)
            status = 'ok' if exit_code == 0 else 'error'
            if record and exit_code == 0:
                result_hash = validate_result(args.result, args.task_id, strict=bool(args.request))
        except subprocess.TimeoutExpired:
            exit_code, status, error = 124, 'timeout', 'process group timed out'
        except (ValueError, OSError) as exc:
            exit_code = 127 if isinstance(exc, OSError) and not isinstance(exc, FileNotFoundError) else 1
            if isinstance(exc, FileNotFoundError) and not (args.result and args.result.exists()):
                exit_code = 127
            status, error = 'error', str(exc)
            print(error, file=sys.stderr)
        log(args.log, args.name, attempt, status, exit_code)
        if record and (exit_code == 0 or attempt > args.retries or record.stale()):
            record.transition(status, exit_code, attempt, error or (None if exit_code == 0 else status), result_hash)
        if exit_code == 0:
            return 0
        if record and record.stale():
            # Do not overwrite partial output from an unsuccessful attempt.
            return exit_code
        if attempt <= args.retries:
            time.sleep(1)
    return exit_code


if __name__ == '__main__':
    sys.exit(main())
