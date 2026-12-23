import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import subprocess

from bugbot.core.errors import SandboxError
from bugbot.execution.test_runner import run_test


class TestRunnerTests(unittest.TestCase):
    def test_success(self):
        with tempfile.TemporaryDirectory() as temp:
            result = run_test(
                [sys.executable, "-c", "print('PASS')"], Path(temp)
            )
            self.assertTrue(result.passed)
            self.assertIn("PASS", result.stdout)

    def test_failure(self):
        with tempfile.TemporaryDirectory() as temp:
            result = run_test(
                [sys.executable, "-c", "raise SystemExit(1)"], Path(temp)
            )
            self.assertFalse(result.passed)
            self.assertEqual(result.return_code, 1)

    @patch("bugbot.execution.test_runner.subprocess.run")
    def test_timeout(self, run):
        run.side_effect = subprocess.TimeoutExpired("test", 1)
        with tempfile.TemporaryDirectory() as temp:
            result = run_test(["test"], Path(temp))
            self.assertTrue(result.timed_out)
            self.assertFalse(result.passed)

    def test_rejects_empty_command(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(ValueError):
                run_test([], Path(temp))

    def test_rejects_missing_directory(self):
        with self.assertRaises(SandboxError):
            run_test([sys.executable, "-V"], Path("/missing/bugbot-dir"))


if __name__ == "__main__":
    unittest.main()
