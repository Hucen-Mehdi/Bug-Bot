import unittest

from bugbot.agents.agents import TOOL_ALLOWLIST, Reviewer
from bugbot.diagnosis.analyzer import Diagnosis

DIAG = Diagnosis("cause", ["calc.py"], "why", "fix")

class ReviewerTests(unittest.TestCase):
    def test_accepts_small_in_scope_edit(self):
        r = Reviewer().review([{"path": "calc.py", "old": "a-b", "new": "a+b"}], DIAG)
        self.assertTrue(r.accepted)
    def test_rejects_blocked_path(self):
        r = Reviewer().review([{"path": ".github/workflows/ci.yml", "old": "a", "new": "b"}], DIAG)
        self.assertFalse(r.accepted)
    def test_rejects_test_tampering(self):
        r = Reviewer().review([{"path": "test_calc.py", "old": "a", "new": "b"}], DIAG)
        self.assertFalse(r.accepted)
    def test_allowlists_are_least_privilege(self):
        self.assertNotIn("propose_edits", TOOL_ALLOWLIST["reviewer"])
        self.assertNotIn("run_tests", TOOL_ALLOWLIST["fixer"])
