import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


RUNNER = Path(__file__).with_name("run_job.py")


class RunJobTest(unittest.TestCase):
    def run_job(self, directory, *command, timeout="2", retries="0"):
        log = directory / "job.log"
        completed = subprocess.run(
            [
                sys.executable,
                str(RUNNER),
                "--name",
                "test",
                "--timeout",
                timeout,
                "--retries",
                retries,
                "--log",
                str(log),
                "--",
                *command,
            ]
        )
        return completed, log.read_text(encoding="utf-8")

    def test_success(self):
        with tempfile.TemporaryDirectory() as temporary:
            completed, log = self.run_job(Path(temporary), sys.executable, "-c", "pass")
        self.assertEqual(completed.returncode, 0)
        self.assertIn("status=ok exit=0", log)

    def test_timeout(self):
        with tempfile.TemporaryDirectory() as temporary:
            completed, log = self.run_job(
                Path(temporary), sys.executable, "-c", "import time; time.sleep(1)", timeout="0.01"
            )
        self.assertEqual(completed.returncode, 124)
        self.assertIn("status=timeout exit=124", log)

    def test_retry(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            marker = directory / "marker"
            code = (
                "from pathlib import Path; import sys; "
                f"p=Path({str(marker)!r}); existed=p.exists(); p.touch(); sys.exit(0 if existed else 1)"
            )
            completed, log = self.run_job(directory, sys.executable, "-c", code, retries="1")
        self.assertEqual(completed.returncode, 0)
        self.assertEqual(log.count("attempt="), 2)


if __name__ == "__main__":
    unittest.main()
