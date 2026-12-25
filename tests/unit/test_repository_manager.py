import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bugbot.core.errors import RepositoryError
from bugbot.repository.manager import clone_repository


class RepositoryManagerTests(unittest.TestCase):
    def test_rejects_non_github_url(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(RepositoryError):
                clone_repository("https://example.com/user/repo", Path(temp))

    def test_rejects_invalid_repository_path(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(RepositoryError):
                clone_repository("https://github.com/user", Path(temp))

    @patch("bugbot.repository.manager.subprocess.run")
    def test_clones_repository(self, run):
        with tempfile.TemporaryDirectory() as temp:
            result = clone_repository(
                "https://github.com/example/project.git", Path(temp)
            )
            self.assertEqual(result, (Path(temp) / "project").resolve())
            run.assert_called_once()

    @patch("bugbot.repository.manager.subprocess.run")
    def test_does_not_overwrite_existing_directory(self, run):
        with tempfile.TemporaryDirectory() as temp:
            existing = Path(temp) / "project"
            existing.mkdir()

            with self.assertRaises(RepositoryError):
                clone_repository("https://github.com/example/project", Path(temp))

            run.assert_not_called()

    @patch("bugbot.repository.manager.subprocess.run")
    def test_handles_clone_failure(self, run):
        import subprocess
        run.side_effect = subprocess.CalledProcessError(128, "git")

        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(RepositoryError):
                clone_repository("https://github.com/example/project", Path(temp))


if __name__ == "__main__":
    unittest.main()
