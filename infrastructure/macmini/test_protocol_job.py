import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

RUNNER = Path(__file__).with_name('run_job.py')

class ProtocolTest(unittest.TestCase):
    def test_success_status_and_result(self):
        with tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR')) as tmp:
            root = Path(tmp)
            result = root / 'result.txt'
            status = root / 'status.json'
            proc = subprocess.run([sys.executable, str(RUNNER), '--name', 'protocol-test', '--task-id', 'test-001', '--status', str(status), '--result', str(result), '--log', str(root / 'task.log'), '--', sys.executable, '-c', f'from pathlib import Path; Path({str(result)!r}).write_text("verified")'], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(status.read_text())
            self.assertEqual(data['task_id'], 'test-001')
            self.assertEqual(data['status'], 'ok')
            self.assertEqual(data['exit_code'], 0)
            self.assertEqual(data['result_ref'], str(result))
            self.assertTrue(data['started_at'])
            self.assertTrue(data['finished_at'])
            self.assertEqual(result.read_text(), 'verified')

    def test_failure_states(self):
        cases = [('missing', 'pass', 3, 'error', 1),
                 ('stale', 'pass', 3, 'error', 1),
                 ('error', 'raise SystemExit(7)', 3, 'error', 7),
                 ('timeout', 'import time; time.sleep(2)', .05, 'timeout', 124),
                 ('spawn', None, 3, 'error', 127)]
        for name, code, timeout, expected, exit_code in cases:
            with self.subTest(name=name), tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR')) as tmp:
                root = Path(tmp)
                result, status = root / 'result.txt', root / 'status.json'
                if name == 'stale':
                    result.write_text('old')
                cmd = [sys.executable, '-c', code] if code else [str(root / 'absent-command')]
                proc = subprocess.run([sys.executable, str(RUNNER), '--name', name, '--task-id', name, '--status', str(status), '--result', str(result), '--timeout', str(timeout), '--log', str(root / 'task.log'), '--', *cmd], capture_output=True, text=True)
                self.assertEqual(proc.returncode, exit_code, proc.stderr)
                data = json.loads(status.read_text())
                self.assertEqual(data['status'], expected)
                self.assertEqual(data['exit_code'], exit_code)
                self.assertTrue(data['error'])

if __name__ == '__main__':
    unittest.main()
