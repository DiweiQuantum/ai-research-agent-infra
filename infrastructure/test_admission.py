import json
import os
import tempfile
import unittest

from infrastructure import admission

STATE = os.path.join(os.path.dirname(__file__), "director_state")


class AdmissionTest(unittest.TestCase):
    def test_lab_experiment_needs_user(self):
        r = admission.action(STATE, "project-a", "lab_experiment")
        self.assertTrue(r["needs_user"]); self.assertFalse(r["allowed"])

    def test_commander_decides_main_line_but_reports(self):
        r = admission.action(STATE, "project-a", "change_main_line")
        self.assertTrue(r["allowed"]); self.assertFalse(r["needs_user"])
        self.assertIn("audience", r["report"])

    def test_routine_kind_has_no_report(self):
        self.assertNotIn("report", admission.action(STATE, "project-a", "literature"))

    def test_unknown_kind_fails_closed(self):
        self.assertTrue(admission.action(STATE, "project-a", "teleport")["needs_user"])

    def test_open_gpu_gate_returns_conditions(self):
        r = admission.action(STATE, "project-a", "compute_run", resource="pc_gpu")
        self.assertTrue(r["allowed"])
        self.assertIn("never during interactive use", r["conditions"]["conditions"])

    def test_closed_gate_needs_user(self):
        self.assertTrue(admission.action(STATE, "project-a", "compute_run", resource="comsol")["needs_user"])

    def test_infra_share_over_budget_defers_without_user(self):
        r = admission.action(STATE, "project-a", "compute_run", infra=True, runs_today=10, infra_runs_today=2, reversion=3)
        self.assertFalse(r["allowed"]); self.assertFalse(r["needs_user"])

    def test_newrun_key_and_dir(self):
        r = admission.newrun("project-a", "str", "ExampleTopic", "20261205", attempt=2)
        self.assertEqual(r["run_key"], "PRJA-STR-ExampleTopic-20261205-v1")
        self.assertTrue(r["run_dir"].endswith("/a02"))
        self.assertIn("error", admission.newrun("project-a", "XYZ", "A", "20261205"))

    def test_newrun_routes_to_project_profile(self):
        self.assertEqual(admission.newrun("project-a", "FWD", "X", "20261205")["profile"], "prja")

    def test_retry_keeps_key_and_bumps_attempt(self):
        key = "PRJA-FWD-ExampleShape-20261204-v2"
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "FWD", key, "a01"))
            r = admission.retry("project-a", key, d)
            self.assertEqual((r["run_key"], r["attempt"]), (key, 2))
            os.makedirs(os.path.join(d, "FWD", key, "a02"))
            self.assertEqual(admission.retry("project-a", key, d)["attempt"], 3)
        self.assertIn("error", admission.retry("project-a", "bad key"))

    def test_pkg_uses_metadata(self):
        self.assertTrue(admission.pkg("pip")["installed"])
        self.assertFalse(admission.pkg("no-such-package-xyz")["installed"])

    def test_negative_proof_cannot_block(self):
        r = admission.block("proof that no concurrent admission exists anywhere", "Director", "reviewer")
        self.assertFalse(r["block_valid"])

    def test_absent_lock_cannot_block(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(admission.block(f"lock:{d}", "Director", "reviewer")["block_valid"])
            open(os.path.join(d, ".lock"), "w").close()
            self.assertTrue(admission.block(f"lock:{d}", "Director", "reviewer")["block_valid"])
            self.assertFalse(admission.block(f"lock:{d}", "Director", None)["block_valid"])


if __name__ == "__main__":
    unittest.main()
