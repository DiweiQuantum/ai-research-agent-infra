"""Finite project task protocol; no service, credentials, or shell execution.

Lifecycle: queued -> running -> ok | rejected | timeout | error | cancelled (status JSON written
atomically; existing request/status/result files are never reused). Success requires a readable
result JSON with the same task_id and status=ok; its SHA-256 is recorded. Timeout kills the whole
process group (TERM, grace, KILL); it is not container isolation. Requests never store raw argv.
"""
import hashlib
import json
import os
import re
import signal
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path


def now():
    return datetime.now(timezone.utc).isoformat()


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def atomic_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + f'.{os.getpid()}.tmp')
    with temp.open('x', encoding='utf-8') as handle:
        json.dump(data, handle, indent=2)
        handle.write('\n')
    temp.replace(path)


def validate_result(path, task_id, strict=True):
    path = Path(path)
    if not path.is_file() or path.is_symlink():
        raise ValueError('result missing or not a regular file')
    if strict:
        data = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(data, dict) or data.get('task_id') != task_id:
            raise ValueError('result task_id mismatch')
        if data.get('status') != 'ok':
            raise ValueError('result status is not ok')
    return digest(path)


def run_bounded(command, timeout):
    """Unix session group: TERM then unconditional KILL, even if leader exits."""
    process = subprocess.Popen(command, start_new_session=(os.name == 'posix'))
    try:
        return process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        if os.name == 'posix':
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(process.pid, sig)
                except ProcessLookupError:
                    pass
                if sig == signal.SIGTERM:
                    time.sleep(.15)
                    # Reap an exited leader before KILL (macOS may return EPERM
                    # for a group containing only an unreaped zombie).
                    process.poll()
        else:
            process.kill()
        process.wait(timeout=5)
        raise


class TaskRecord:
    def __init__(self, task_id, status, result, log, runner, request=None):
        if not task_id or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}', task_id):
            raise ValueError('invalid task_id')
        self.status = Path(status)
        self.result = Path(result)
        self.log = Path(log)
        self.request = Path(request) if request else None
        refs = [self.status, self.result, self.log] + ([self.request] if self.request else [])
        if len({str(p.resolve()) for p in refs}) != len(refs):
            raise ValueError('artifact paths must be distinct')
        for p in [self.status] + ([self.request] if self.request else []):
            if p.exists() or p.is_symlink():
                raise FileExistsError('status/request already exists; use a fresh task_id')
        if request and (self.log.exists() or self.log.is_symlink()):
            raise FileExistsError('protocol log already exists; use a fresh task_id')
        self.data = dict(task_id=task_id, status=None, started_at=None, finished_at=None,
                         exit_code=None, attempt=0, runner=runner, result_ref=str(self.result),
                         log_ref=str(self.log), error=None, history=[], result_sha256=None)

    def begin(self, target, entrypoint, timeout, retries, inputs=None):
        if self.request:
            atomic_json(self.request, dict(schema_version=1, task_id=self.data['task_id'],
                submitted_at=now(), submitted_by='project-cli', target=target, kind='project-task',
                command_or_entrypoint=entrypoint, input_refs=inputs or [], timeout_seconds=timeout,
                retry_limit=retries, output_refs=[self.result.name, self.log.name, self.status.name]))
        self.transition('queued')

    def transition(self, status, exit_code=None, attempt=0, error=None, result_sha256=None):
        timestamp = now()
        if status == 'running' and self.data['started_at'] is None:
            self.data['started_at'] = timestamp
        self.data.update(status=status, exit_code=exit_code, attempt=attempt, error=error)
        if status not in ('queued', 'running'):
            self.data['finished_at'] = timestamp
        self.data['result_sha256'] = result_sha256
        self.data['history'].append(dict(status=status, at=timestamp, attempt=attempt))
        atomic_json(self.status, self.data)
        self.log.parent.mkdir(parents=True, exist_ok=True)
        with self.log.open('a', encoding='utf-8') as handle:
            handle.write(f"{timestamp} task_id={self.data['task_id']} status={status} attempt={attempt} exit={exit_code}\n")

    def stale(self):
        return self.result.exists() or self.result.is_symlink()


def verify_returned(directory, task_id):
    """Read back exact retrieved artifacts; never infer success from SSH alone."""
    root = Path(directory)
    request = json.loads((root / f'{task_id}.request.json').read_text(encoding='utf-8'))
    status = json.loads((root / f'{task_id}.status.json').read_text(encoding='utf-8'))
    result_path = root / f'{task_id}.result.json'
    if request.get('task_id') != task_id or status.get('task_id') != task_id:
        raise ValueError('returned task_id mismatch')
    basename = lambda value: str(value).replace('\\', '/').rsplit('/', 1)[-1]
    if (basename(status.get('result_ref')) != f'{task_id}.result.json' or
            basename(status.get('log_ref')) != f'{task_id}.log' or
            request.get('output_refs') != [f'{task_id}.result.json', f'{task_id}.log', f'{task_id}.status.json']):
        raise ValueError('returned artifact reference mismatch')
    if status.get('status') not in ('ok','error','timeout','rejected') or not status.get('finished_at'):
        raise ValueError('returned status is not final')
    states = [s['status'] for s in status.get('history', [])]
    if not states or states[0] != 'queued' or states[-1] != status['status']:
        raise ValueError('returned lifecycle mismatch')
    if status['status'] != 'rejected' and 'running' not in states:
        raise ValueError('missing running state')
    log = root / f'{task_id}.log'
    if f'task_id={task_id}' not in log.read_text(encoding='utf-8'):
        raise ValueError('returned log identity mismatch')
    if status['status'] == 'ok':
        result_hash = validate_result(result_path, task_id)
        if status.get('exit_code') != 0 or status.get('result_sha256') != result_hash:
            raise ValueError('returned result hash/exit mismatch')
    else:
        if status.get('exit_code') == 0 or not status.get('error'):
            raise ValueError('failure has success exit or missing error')
        if result_path.exists():
            result = json.loads(result_path.read_text(encoding='utf-8'))
            if result.get('task_id') != task_id or result.get('status') != status['status']:
                raise ValueError('failure result mismatch')
    return status
