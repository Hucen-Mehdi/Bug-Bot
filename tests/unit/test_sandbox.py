import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from bugbot.core.errors import SandboxError
from bugbot.execution.sandbox import run_in_sandbox


class SandboxTests(unittest.TestCase):
    @patch("bugbot.execution.sandbox.subprocess.run")
    def test_runs_with_isolation(self, run):
        run.return_value = Mock(returncode=0, stdout="PASS", stderr="")
        with tempfile.TemporaryDirectory() as temp:
            result = run_in_sandbox("python:3.13-slim", ["python", "-V"], Path(temp))
        self.assertTrue(result.passed)
        args = run.call_args.args[0]
        self.assertIn("--network", args)
        self.assertIn("none", args)
        self.assertIn("--read-only", args)
        self.assertIn("--cap-drop", args)

    def test_rejects_missing_repository(self):
        with self.assertRaises(SandboxError):
            run_in_sandbox("python:3.13-slim", ["python", "-V"], Path("/missing"))

    def test_rejects_empty_image(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(ValueError):
                run_in_sandbox("", ["python", "-V"], Path(temp))

    def test_rejects_empty_command(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(ValueError):
                run_in_sandbox("python:3.13-slim", [], Path(temp))

    @patch("bugbot.execution.sandbox.subprocess.run")
    def test_handles_timeout(self, run):
        import subprocess
        run.side_effect = subprocess.TimeoutExpired("docker", 1)
        with tempfile.TemporaryDirectory() as temp:
            result = run_in_sandbox("python:3.13-slim", ["python", "-V"], Path(temp))
        self.assertTrue(result.timed_out)
        self.assertFalse(result.passed)


if __name__ == "__main__":
    unittest.main()
