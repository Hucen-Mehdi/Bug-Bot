import subprocess
import tempfile
import unittest
from pathlib import Path

from bugbot.core.errors import PatchError
from bugbot.patches.apply import apply_patch


class PatchApplyTests(unittest.TestCase):
    def create_repo(self, root):
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        subprocess.run(["git", "config", "core.autocrlf", "false"], cwd=root, check=True)
        subprocess.run(["git", "-C", str(root), "config", "user.email", "test@example.com"], check=True)
        subprocess.run(["git", "-C", str(root), "config", "user.name", "Test"], check=True)
        (root / "app.py").write_bytes(b"value = 1\n")
        subprocess.run(["git", "-C", str(root), "add", "."], check=True)
        subprocess.run(["git", "-C", str(root), "commit", "-m", "initial"], check=True, capture_output=True)

    def test_applies_valid_patch(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.create_repo(root)
            patch = """diff --git a/app.py b/app.py
--- a/app.py
+++ b/app.py
@@ -1 +1 @@
-value = 1
+value = 2
"""
            self.assertEqual(apply_patch(root, patch), ["app.py"])
            self.assertEqual((root / "app.py").read_text(), "value = 2\n")

    def test_rejects_invalid_patch(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(PatchError):
                apply_patch(Path(temp), "invalid")

    def test_rejects_missing_repository(self):
        with self.assertRaises(PatchError):
            apply_patch(Path("/missing/bugbot-repo"), "invalid")

    def test_rejects_patch_that_does_not_match(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.create_repo(root)
            patch = """diff --git a/app.py b/app.py
--- a/app.py
+++ b/app.py
@@ -1 +1 @@
-wrong
+value = 2
"""
            with self.assertRaises(PatchError):
                apply_patch(root, patch)
            self.assertEqual((root / "app.py").read_text(), "value = 1\n")


if __name__ == "__main__":
    unittest.main()
