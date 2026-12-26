import pytest
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from bugbot.core.errors import SandboxError
from bugbot.core.orchestrator import normalize_test_command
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
        self.assertIn("HYPOTHESIS_STORAGE_DIRECTORY=/tmp/hypothesis", args)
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


def test_string_test_command_is_wrapped_for_shell():
    assert normalize_test_command("python -m pytest -q") == ["sh", "-c", "python -m pytest -q"]
    assert normalize_test_command(["python", "-m", "pytest"]) == ["python", "-m", "pytest"]


def test_sandbox_rejects_string_command(tmp_path):
    with pytest.raises(ValueError):
        run_in_sandbox("python:3.12-slim", "python -m pytest", tmp_path)


def test_sandbox_mount_has_no_invalid_rw_field(tmp_path, monkeypatch):
    captured={}
    class R: returncode=0; stdout=""; stderr=""
    def fake_run(args, **kwargs): captured["args"]=args; return R()
    monkeypatch.setattr("bugbot.execution.sandbox.subprocess.run", fake_run)
    run_in_sandbox("python:3.12-slim", ["python", "-V"], tmp_path)
    mount=[a for a in captured["args"] if a.startswith("type=bind")][0]
    assert not mount.endswith(",rw")
