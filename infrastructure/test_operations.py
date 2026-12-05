import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from infrastructure.operations import check_project_health, check_heartbeat, render_notification, rotation_plan


class OperationsTest(unittest.TestCase):
    def test_project_health_requires_ok_result_and_recent_log(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            result = root / "result.json"
            log = root / "job.log"
            result.write_text(json.dumps({"status": "ok"}), encoding="utf-8")
            log.write_text("status=ok\n", encoding="utf-8")
            report = check_project_health(result, log, max_age_seconds=60)
            self.assertTrue(report["healthy"])
            result.write_text(json.dumps({"status": "error"}), encoding="utf-8")
            self.assertFalse(check_project_health(result, log, 60)["healthy"])

    def test_heartbeat_checks_status_and_disk_threshold(self):
        with tempfile.TemporaryDirectory() as temp:
            status = Path(temp) / "heartbeat.json"
            status.write_text(json.dumps({"status": "ok", "heartbeat": "2026-10-12T23:00:00+00:00"}), encoding="utf-8")
            usage = type("Usage", (), {"free": 500})()
            with patch("infrastructure.operations.shutil.disk_usage", return_value=usage):
                report = check_heartbeat(status, Path(temp), min_free_bytes=400)
            self.assertTrue(report["healthy"])
            with patch("infrastructure.operations.shutil.disk_usage", return_value=type("Usage", (), {"free": 399})()):
                self.assertFalse(check_heartbeat(status, Path(temp), 400)["healthy"])

    def test_notification_redacts_secret_like_values_without_sending(self):
        output = render_notification("job failure", "token=abc123 password: hunter2 host=100.64.1.2")
        self.assertEqual(output["sent"], False)
        self.assertNotIn("abc123", json.dumps(output))
        self.assertNotIn("hunter2", json.dumps(output))
        self.assertNotIn("100.64.1.2", json.dumps(output))
        self.assertIn("[REDACTED]", output["details"])

    def test_rotation_plan_is_dry_run_data_only(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "app.log"
            path.write_bytes(b"x" * 12)
            plan = rotation_plan(path, max_bytes=10, keep=3)
            self.assertTrue(plan["would_rotate"])
            self.assertEqual(plan["action"], "dry-run-only")
            self.assertTrue(path.exists())


if __name__ == "__main__":
    unittest.main()
