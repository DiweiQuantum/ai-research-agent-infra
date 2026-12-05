import contextlib
import hashlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

from infrastructure.delivery_check import (FAILED, PASSED, SUMS_NAME, VERDICT_NAME, main,
                                           parse_sums, record_verdict, verify_run, write_sums)


def make_run(root, result=None, extra=None, sums=True):
    """Build a well-formed run dir; tests then break one thing at a time."""
    root.mkdir(parents=True, exist_ok=True)
    files = []
    if result is not None:
        (root / 'result.json').write_text(json.dumps(result), encoding='utf-8')
        files.append('result.json')
    for name, text in (extra or {}).items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding='utf-8')
        files.append(name)
    if sums:
        write_sums(root, files)
    return root


class DeliveryCheckTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.run_dir = self.tmp / 'run'

    def tearDown(self):
        self._tmp.cleanup()

    def assertFailed(self, verdict, fragment):
        self.assertEqual(verdict['verdict'], FAILED, verdict)
        self.assertTrue(any(fragment in e for e in verdict['errors']), verdict['errors'])

    # --- passing runs -------------------------------------------------
    def test_complete_run_passes_and_reports_result_hash(self):
        make_run(self.run_dir, {'task_id': 'T1', 'status': 'ok'}, {'REPORT.md': '# r\n', 'data/x.csv': '1,2\n'})
        v = verify_run(self.run_dir, task_id='T1', require=['REPORT.md'])
        self.assertEqual(v['verdict'], PASSED, v)
        self.assertEqual(v['errors'], [])
        self.assertEqual(sorted(v['verified_files']), ['REPORT.md', 'data/x.csv', 'result.json'])
        self.assertEqual(v['result_sha256'],
                         hashlib.sha256((self.run_dir / 'result.json').read_bytes()).hexdigest())

    def test_result_without_status_field_passes(self):
        make_run(self.run_dir, {'value': 3.2})
        self.assertEqual(verify_run(self.run_dir)['verdict'], PASSED)

    def test_binary_marker_dot_slash_and_comments_accepted(self):
        make_run(self.run_dir, {'status': 'completed'}, sums=False)
        h = hashlib.sha256((self.run_dir / 'result.json').read_bytes()).hexdigest()
        (self.run_dir / SUMS_NAME).write_text(f'# produced by hermes\n{h.upper()} *./result.json\n')
        self.assertEqual(verify_run(self.run_dir)['verdict'], PASSED)

    def test_unlisted_file_is_warning_not_failure(self):
        make_run(self.run_dir, {'status': 'ok'})
        (self.run_dir / 'run.log').write_text('progress...\n')
        v = verify_run(self.run_dir)
        self.assertEqual(v['verdict'], PASSED)
        self.assertTrue(any('run.log' in w for w in v['warnings']))

    # --- the "completed without artifact" failure ----------------------
    def test_missing_run_dir_fails(self):
        self.assertFailed(verify_run(self.tmp / 'nope'), 'run directory missing')

    def test_progress_text_only_fails(self):
        self.run_dir.mkdir()
        (self.run_dir / 'progress.md').write_text('Run completed successfully!\n')
        v = verify_run(self.run_dir)
        self.assertFailed(v, 'result JSON missing')
        self.assertFailed(v, f'{SUMS_NAME} missing')

    def test_missing_sums_fails(self):
        make_run(self.run_dir, {'status': 'ok'}, sums=False)
        self.assertFailed(verify_run(self.run_dir), f'{SUMS_NAME} missing')

    def test_sums_listing_missing_file_fails(self):
        make_run(self.run_dir, {'status': 'ok'}, {'REPORT.md': 'x'})
        (self.run_dir / 'REPORT.md').unlink()
        self.assertFailed(verify_run(self.run_dir), 'listed file missing or not a regular file: REPORT.md')

    def test_result_missing_but_listed_fails(self):
        make_run(self.run_dir, {'status': 'ok'})
        (self.run_dir / 'result.json').unlink()
        self.assertFailed(verify_run(self.run_dir), 'result JSON missing')

    def test_tampered_file_fails_checksum(self):
        make_run(self.run_dir, {'status': 'ok', 'value': 1})
        (self.run_dir / 'result.json').write_text(json.dumps({'status': 'ok', 'value': 2}))
        self.assertFailed(verify_run(self.run_dir), 'checksum mismatch: result.json')

    def test_result_not_listed_in_sums_fails(self):
        make_run(self.run_dir, {'status': 'ok'}, {'REPORT.md': 'x'}, sums=False)
        write_sums(self.run_dir, ['REPORT.md'])
        self.assertFailed(verify_run(self.run_dir), 'required artifact not listed in SHA256SUMS: result.json')

    def test_required_artifact_missing_fails(self):
        make_run(self.run_dir, {'status': 'ok'})
        v = verify_run(self.run_dir, require=['verification.json'])
        self.assertFailed(v, 'required artifact missing: verification.json')
        self.assertFailed(v, 'not listed in SHA256SUMS: verification.json')

    # --- bad content ---------------------------------------------------
    def test_invalid_json_fails(self):
        self.run_dir.mkdir()
        (self.run_dir / 'result.json').write_text('{not json')
        write_sums(self.run_dir, ['result.json'])
        self.assertFailed(verify_run(self.run_dir), 'result JSON unreadable')

    def test_non_object_json_fails(self):
        make_run(self.run_dir, [1, 2])
        self.assertFailed(verify_run(self.run_dir), 'not an object')

    def test_failure_status_in_result_fails(self):
        for status in ('error', 'FAILED', 'Timeout', 'abstain'):
            with self.subTest(status=status):
                d = self.tmp / status
                make_run(d, {'status': status})
                self.assertFailed(verify_run(d), 'failure status')

    def test_task_id_mismatch_fails(self):
        make_run(self.run_dir, {'task_id': 'A', 'status': 'ok'})
        self.assertFailed(verify_run(self.run_dir, task_id='B'), 'task_id mismatch')

    def test_empty_sums_fails(self):
        make_run(self.run_dir, {'status': 'ok'}, sums=False)
        (self.run_dir / SUMS_NAME).write_text('\n')
        self.assertFailed(verify_run(self.run_dir), 'is empty')

    def test_malformed_traversal_and_duplicate_lines_fail(self):
        h = '0' * 64
        entries, errors = parse_sums(
            f'nothex  a\n{h}  ../escape\n{h}  /abs\n{h}  C:/win\n{h}  a\n{h}  a\n{h}  {SUMS_NAME}\n')
        self.assertEqual(list(entries), ['a'])
        joined = ' | '.join(errors)
        for fragment in ('line 1 malformed', 'line 2 path escapes', 'line 3 path escapes',
                         'line 4 path escapes', 'line 6 duplicate', 'must not list itself'):
            self.assertIn(fragment, joined)

    def test_traversal_entry_fails_run(self):
        make_run(self.run_dir, {'status': 'ok'})
        (self.tmp / 'outside.txt').write_text('x')
        with open(self.run_dir / SUMS_NAME, 'a') as handle:
            handle.write(hashlib.sha256(b'x').hexdigest() + '  ../outside.txt\n')
        self.assertFailed(verify_run(self.run_dir), 'path escapes run dir')

    @unittest.skipUnless(hasattr(os, 'symlink'), 'symlinks unsupported')
    def test_symlinked_result_fails(self):
        self.run_dir.mkdir()
        target = self.tmp / 'real.json'
        target.write_text('{"status": "ok"}')
        (self.run_dir / 'result.json').symlink_to(target)
        (self.run_dir / SUMS_NAME).write_text(
            hashlib.sha256(target.read_bytes()).hexdigest() + '  result.json\n')
        self.assertFailed(verify_run(self.run_dir), 'result JSON missing or not a regular file')

    # --- recording the verdict ------------------------------------------
    def test_record_verdict_stamps_status_file_failed(self):
        self.run_dir.mkdir()
        status = self.tmp / 'status.json'
        status.write_text(json.dumps({'task_id': 'T', 'status': 'completed'}))
        v = verify_run(self.run_dir)
        record_verdict(v, status)
        data = json.loads(status.read_text())
        self.assertEqual(data['status'], FAILED)
        self.assertEqual(data['reported_status'], 'completed')
        self.assertTrue(data['delivery_errors'])
        self.assertEqual(json.loads((self.run_dir / VERDICT_NAME).read_text())['verdict'], FAILED)
        # Re-checking keeps the original claim rather than overwriting it with FAILED.
        record_verdict(verify_run(self.run_dir), status)
        self.assertEqual(json.loads(status.read_text())['reported_status'], 'completed')

    def test_verdict_file_does_not_break_a_later_check(self):
        make_run(self.run_dir, {'status': 'ok'})
        record_verdict(verify_run(self.run_dir))
        v = verify_run(self.run_dir)
        self.assertEqual(v['verdict'], PASSED)
        self.assertEqual(v['warnings'], [])

    def test_cli_exit_codes_and_batch(self):
        good = make_run(self.tmp / 'good', {'status': 'ok'})
        bad = self.tmp / 'bad'
        bad.mkdir()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(main([str(good)]), 0)
            self.assertEqual(main([str(good), str(bad), '--record']), 1)
        self.assertTrue((bad / VERDICT_NAME).is_file())
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as ctx:
            main([str(good), str(bad), '--task-id', 'X'])
        self.assertEqual(ctx.exception.code, 2)


if __name__ == '__main__':
    unittest.main()
