import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import check_large_files as clf  # noqa: E402
import data_manifest as dm  # noqa: E402


class DataManifestTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "runs").mkdir()
        (self.root / "runs" / "a.bin").write_bytes(b"abc")

    def tearDown(self):
        self.tmp.cleanup()

    def test_known_answer_hash_and_roundtrip(self):
        doc = dm.build(self.root, ["runs/a.bin"], "CC-BY-4.0", "input")
        e = doc["entries"][0]
        self.assertEqual(e["sha256"], "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad")
        self.assertEqual((e["path"], e["bytes"]), ("runs/a.bin", 3))
        self.assertEqual(dm.verify(self.root, doc), [])

    def test_verify_detects_tamper_and_missing(self):
        doc = dm.build(self.root, ["runs/a.bin"], "x", "input")
        (self.root / "runs" / "a.bin").write_bytes(b"abd")
        self.assertTrue(dm.verify(self.root, doc)[0].startswith("HASH"))
        (self.root / "runs" / "a.bin").unlink()
        self.assertTrue(dm.verify(self.root, doc)[0].startswith("MISSING"))

    def test_schema_rejects_escape_paths_and_bad_fields(self):
        bad = {"schema": dm.SCHEMA, "entries": [
            {"path": "../etc/passwd", "sha256": "0" * 64, "bytes": 1, "role": "input", "license": "x"},
            {"path": "ok", "sha256": "XYZ", "bytes": -1, "role": "other", "license": ""}]}
        errs = dm.schema_errors(bad)
        for needle in ("'..'", "sha256", "bytes", "role", "license"):
            self.assertTrue(any(needle in e for e in errs), needle)

    def test_cli_check_passes_valid_manifest(self):
        m = self.root / "m.json"
        m.write_text(json.dumps(dm.build(self.root, ["runs/a.bin"], "x", "fixture")))
        self.assertEqual(dm.main(["check", str(m)]), 0)


class LargeFileTests(unittest.TestCase):
    def test_flags_only_unlisted_oversized(self):
        with tempfile.TemporaryDirectory() as d:
            repo = Path(d)
            subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
            (repo / "big.bin").write_bytes(b"x" * 21)
            (repo / "ok.bin").write_bytes(b"x" * 21)
            (repo / "small.txt").write_text("hi")
            (repo / ".large-files-allowlist").write_text("ok.bin")
            subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
            hits = clf.oversized(repo, clf.tracked_files(repo), 20, clf.read_allowlist(repo / ".large-files-allowlist"))
            self.assertEqual(hits, [("big.bin", 21)])


if __name__ == "__main__":
    unittest.main()
