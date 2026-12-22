import tempfile
import unittest
from pathlib import Path

from bugbot.repository.inspector import inspect_repository
from bugbot.repository.language import detect_languages


class RepositoryTests(unittest.TestCase):
    def test_detects_multiple_languages(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "app.py").touch()
            (root / "app.ts").touch()
            (root / "main.rs").touch()
            self.assertEqual(
                detect_languages(root),
                ["python", "rust", "typescript"],
            )

    def test_ignores_dependency_directories(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "app.py").touch()
            ignored = root / "node_modules"
            ignored.mkdir()
            (ignored / "package.js").touch()
            self.assertEqual(detect_languages(root), ["python"])

    def test_inspector_prioritizes_tests(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "app.py").touch()
            (root / "test_app.py").touch()
            files = inspect_repository(root)
            self.assertEqual(files[0].path, "test_app.py")

    def test_inspector_respects_file_limit(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for name in ("a.py", "b.py", "c.py"):
                (root / name).touch()
            self.assertEqual(len(inspect_repository(root, max_files=2)), 2)


if __name__ == "__main__":
    unittest.main()
