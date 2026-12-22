import unittest

from bugbot.core.errors import PatchError
from bugbot.patches.parser import validate_patch


class PatchParserTests(unittest.TestCase):
    def test_valid_patch(self):
        patch = """diff --git a/app.py b/app.py
--- a/app.py
+++ b/app.py
@@ -1 +1 @@
-old
+new
"""
        self.assertEqual(validate_patch(patch), ["app.py"])

    def test_multiple_files(self):
        patch = """diff --git a/a.py b/a.py
--- a/a.py
+++ b/a.py
@@ -1 +1 @@
-a
+b
diff --git a/b.py b/b.py
--- a/b.py
+++ b/b.py
@@ -1 +1 @@
-c
+d
"""
        self.assertEqual(validate_patch(patch), ["a.py", "b.py"])

    def test_rejects_empty_patch(self):
        with self.assertRaises(PatchError):
            validate_patch(" ")

    def test_rejects_malformed_header(self):
        with self.assertRaises(PatchError):
            validate_patch("diff --git invalid")

    def test_rejects_path_traversal(self):
        patch = """diff --git a/../secret.py b/../secret.py
--- a/../secret.py
+++ b/../secret.py
"""
        with self.assertRaises(PatchError):
            validate_patch(patch)

    def test_rejects_duplicate_files(self):
        patch = """diff --git a/app.py b/app.py
--- a/app.py
+++ b/app.py
diff --git a/app.py b/app.py
--- a/app.py
+++ b/app.py
"""
        with self.assertRaises(PatchError):
            validate_patch(patch)


if __name__ == "__main__":
    unittest.main()
