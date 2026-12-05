import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from infrastructure.backup_manifest import build_manifest, restore_from_manifest


class BackupManifestTest(unittest.TestCase):
    def test_manifest_excludes_secret_and_cache_files_and_restore_matches_hashes(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "source"
            dest = Path(temp) / "backup"
            restore = Path(temp) / "restore"
            (root / "docs").mkdir(parents=True)
            (root / "cache").mkdir()
            (root / ".env").write_text("SECRET=do-not-copy", encoding="utf-8")
            (root / "docs" / "README.md").write_text("verified", encoding="utf-8")
            (root / "cache" / "x.txt").write_text("cache", encoding="utf-8")
            manifest = build_manifest(root, dest)
            names = [entry["path"] for entry in manifest["files"]]
            self.assertEqual(names, ["docs/README.md"])
            result = restore_from_manifest(dest, restore, manifest)
            self.assertTrue(result["verified"])
            self.assertEqual((restore / "docs" / "README.md").read_text(encoding="utf-8"), "verified")
            self.assertFalse((restore / ".env").exists())


if __name__ == "__main__":
    unittest.main()
