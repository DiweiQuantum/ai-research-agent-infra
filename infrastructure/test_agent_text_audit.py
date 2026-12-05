import json
import os
import tempfile
import unittest

from infrastructure import agent_text_audit as t

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def write(d, rel, text):
    p = os.path.join(d, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as fh:
        fh.write(text)


GS = {"resource_gates": {"pc_gpu": {"open": True, "aliases": ["PC/GPU"]},
                         "comsol": {"open": False, "aliases": ["COMSOL"]}}}


class AuditTest(unittest.TestCase):
    def test_family_and_superseded(self):
        self.assertEqual(t.family_of("DIRECTOR_BRIEF_20261205-1700.md"), ("DIRECTOR_BRIEF", "202612051700"))
        with tempfile.TemporaryDirectory() as d:
            write(d, "_infra/BRIEF_20261201-0900.md", "old")
            write(d, "_infra/BRIEF_20261205-1700.md", "new")
            write(d, "_archive/BRIEF_20261101-0900.md", "skipped")
            rows = {r["path"]: r for r in t.inventory(d)}
            self.assertTrue(rows["_infra/BRIEF_20261201-0900.md"]["superseded"])
            self.assertFalse(rows["_infra/BRIEF_20261205-1700.md"]["superseded"])
            self.assertNotIn("_archive/BRIEF_20261101-0900.md", rows)

    def test_contradiction_detected_near_alias_only(self):
        bad = "Keep PC/GPU gates closed; only Mac CPU."
        self.assertEqual(t.contradictions("p", bad, GS)[0]["gate"], "pc_gpu")
        ok = "PC/GPU gate — OPEN for L0 compute under shared-machine rules, check load first and never pre-empt other projects. COMSOL is unchanged."
        self.assertEqual(t.contradictions("p", ok, GS), [])

    def test_lint_budget_stale_and_contradiction(self):
        with tempfile.TemporaryDirectory() as d:
            write(d, "00_START_HERE.md", "x" * 100)
            write(d, "_infra/BRIEF_20261205-1700.md", "PC/GPU closed.")
            boot = {"max_bytes": 50, "files": ["00_START_HERE.md", "newest:_infra/BRIEF_*.md"]}
            res = t.lint(d, boot, GS)
            rules = {e["rule"] for e in res["errors"]}
            self.assertEqual(rules, {"boot_budget", "contradicts_gates_state"})
            boot = {"max_bytes": 500, "files": ["00_START_HERE.md"]}
            self.assertTrue(t.lint(d, boot, GS)["ok"])

    def test_classify(self):
        self.assertEqual(t.classify_line("Never edit; result.json must exist with SHA256SUMS."), "enforceable")
        self.assertEqual(t.classify_line("Only lab work, spending, publishing and deleting data need the user."), "restates_code")
        self.assertEqual(t.classify_line("Always prefer the cheapest falsifying step."), "judgment")
        self.assertIsNone(t.classify_line("Background paragraph."))


class RepoInstructionBudget(unittest.TestCase):
    """Root instructions stay small; process prose belongs in code."""

    def test_agents_md_budget(self):
        self.assertLessEqual(os.path.getsize(os.path.join(ROOT, "AGENTS.md")), 1500)

    def test_no_process_prose_in_infrastructure(self):
        md = [f for f in os.listdir(os.path.join(ROOT, "infrastructure")) if f.endswith(".md")]
        self.assertEqual(md, [], "write a docstring, test or lint instead of a Markdown rule file")


if __name__ == "__main__":
    unittest.main()
