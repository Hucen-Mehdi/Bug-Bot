import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import validate
from bugbot.cli import main as cli_main
from bugbot.core.config import Settings


class CliTests(unittest.TestCase):
    def test_languages_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "a.py").write_text("x = 1\n")
            out = io.StringIO()
            with redirect_stdout(out):
                code = cli_main(["languages", tmp])
            self.assertEqual(code, 0)
            self.assertIn("python", out.getvalue().lower())

    def test_inspect_missing_directory_is_clean_error(self):
        err = io.StringIO()
        with redirect_stderr(err):
            code = cli_main(["inspect", "/no/such/directory"])
        self.assertEqual(code, 2)
        self.assertIn("error:", err.getvalue())

    def test_error_becomes_github_actions_annotation_without_secrets(self):
        out, err = io.StringIO(), io.StringIO()
        with patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}):
            with redirect_stdout(out), redirect_stderr(err):
                code = cli_main(["inspect", "/no/such/nvapi-secret123"])
        self.assertEqual(code, 2)
        self.assertIn("::error title=Bug-Bot error::", out.getvalue())
        self.assertNotIn("nvapi-secret123", out.getvalue() + err.getvalue())
        self.assertIn("nvapi-***", out.getvalue())

    def test_no_command_shows_help_and_returns_2(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli_main([])
        self.assertEqual(code, 2)
        self.assertIn("usage:", out.getvalue())


class ValidateTaskTests(unittest.TestCase):
    def _write(self, task):
        tmp = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
        json.dump(task, tmp)
        tmp.close()
        self.addCleanup(Path(tmp.name).unlink, missing_ok=True)
        return tmp.name

    def _valid(self):
        return {"id": "demo-1", "repo": "https://example.com/r.git", "fix_commit": "a" * 40, "test_files": ["tests/test_x.py"], "image": "python:3.12-slim", "setup": "true", "test": "python -m pytest -q", "expect_in_failure": "AssertionError"}

    def test_valid_task_loads(self):
        task = validate.load_task(self._write(self._valid()))
        self.assertEqual(task["id"], "demo-1")

    def test_missing_field_rejected(self):
        task = self._valid(); del task["test"]
        with self.assertRaises(ValueError):
            validate.load_task(self._write(task))

    def test_unsafe_id_rejected(self):
        task = self._valid(); task["id"] = "../escape"
        with self.assertRaises(ValueError):
            validate.load_task(self._write(task))

    def test_path_traversal_test_file_rejected(self):
        task = self._valid(); task["test_files"] = ["../secret.py"]
        with self.assertRaises(ValueError):
            validate.load_task(self._write(task))

    def test_missing_file_returns_2_not_traceback(self):
        err = io.StringIO()
        with redirect_stderr(err):
            code = validate.main(["/no/such/task.json"])
        self.assertEqual(code, 2)
        self.assertIn("not found", err.getvalue())


class SettingsTests(unittest.TestCase):
    def test_api_key_hidden_from_repr(self):
        settings = Settings(api_key="secret-value-123", model="m", provider="nvidia", base_url="https://example.com/v1", max_attempts=3, max_cost_usd=2.0, request_timeout_s=120, workspace_root=Path("."), log_level="INFO")
        self.assertNotIn("secret-value-123", repr(settings))


if __name__ == "__main__":
    unittest.main()
