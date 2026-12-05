"""Bounded scanner tests use fabricated strings, never actual credentials."""
import json
import tempfile
import unittest
from pathlib import Path
from infrastructure import safety_audit as audit


class SafetyAuditTests(unittest.TestCase):
    def test_no_match_values_in_findings(self):
        synthetic = 'sk-' + 'Ab7' * 12
        findings = audit.scan_text('sample.md', 'api_key="' + synthetic + '"')
        self.assertTrue(findings)
        self.assertNotIn(synthetic, json.dumps(findings))
        self.assertTrue(all(set(f) == {'path', 'line', 'category'} for f in findings))

    def test_low_confidence_placeholder(self):
        hits = audit.scan_text('README.md', 'api_key = "YOUR_API_KEY"')
        self.assertEqual(hits[0]['category'], 'placeholder_false_positive')

    def test_private_key_header_and_generic_assignment(self):
        header = '-----BEGIN ' + 'OPENSSH PRIVATE KEY-----'
        hits = audit.scan_text('sample.md', header + '\ntoken="' + 'x9' * 20 + '"')
        self.assertEqual({h['category'] for h in hits}, {'private_key_header_review', 'generic_secret_assignment_review'})
        self.assertEqual({h['line'] for h in hits}, {1, 2})

    def test_paths_exclude_secrets_symlinks_and_artifacts(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / '.env').write_text('do not read')
            (root / 'private.pem').write_text('do not read')
            (root / 'README.md').write_text('safe')
            (root / 'alias.md').symlink_to(root / '.env')
            (root / 'results').mkdir()
            (root / 'results' / 'sample.json').write_text('{}')
            paths, skipped = audit.select_files(root, ['.env', 'private.pem', 'README.md', 'alias.md', 'results/sample.json'])
            self.assertEqual([str(p.relative_to(root)) for p in paths], ['README.md'])
            self.assertEqual(len(skipped), 4)

    def test_traversal_and_binary_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'binary.md').write_bytes(b'\x00not text')
            paths, skipped = audit.select_files(root, ['../escape.md', 'binary.md'])
            self.assertEqual(paths, [])
            self.assertEqual(len(skipped), 2)


if __name__ == '__main__':
    unittest.main()
