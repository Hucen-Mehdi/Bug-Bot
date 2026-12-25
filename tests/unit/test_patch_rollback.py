import subprocess
import tempfile
import unittest
from pathlib import Path

from bugbot.core.errors import PatchError
from bugbot.patches.apply import apply_patch
from bugbot.patches.rollback import rollback_patch


class PatchRollbackTests(unittest.TestCase):
    def test_restores_original_file(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            subprocess.run(["git", "config", "core.autocrlf", "false"], cwd=root, check=True)
            subprocess.run(["git", "-C", str(root), "config", "user.email", "test@example.com"], check=True)
            subprocess.run(["git", "-C", str(root), "config", "user.name", "Test"], check=True)
            (root / "app.py").write_bytes(b"value = 1\n")
            subprocess.run(["git", "-C", str(root), "add", "."], check=True)
            subprocess.run(["git", "-C", str(root), "commit", "-m", "initial"], check=True, capture_output=True)

            patch = """diff --git a/app.py b/app.py
--- a/app.py
+++ b/app.py
@@ -1 +1 @@
-value = 1
+value = 2
"""
            apply_patch(root, patch)
            self.assertEqual(rollback_patch(root, patch), ["app.py"])
            self.assertEqual((root / "app.py").read_text(), "value = 1\n")

    def test_rejects_invalid_patch(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(PatchError):
                rollback_patch(Path(temp), "invalid")


if __name__ == "__main__":
    unittest.main()
