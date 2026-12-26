import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import simple_loop as loop


def rejected(after=None):
    headers = {} if after is None else {"Retry-After": after}
    return HTTPError("https://example.invalid", 429, "limited", headers, None)


class LoopTests(unittest.TestCase):
    def run_agent(self, replies, results):
        self.events = []
        with patch.object(loop, "preflight", return_value=True), \
             patch.object(loop, "chat", side_effect=replies) as chat, \
             patch.object(loop, "sh", side_effect=results) as shell:
            result = loop.agent("fake", {"test": "pytest original"}, "box",
                                self.events.append, 1)
        self.commands = [c.args[0][-1] for c in shell.call_args_list]
        self.messages = chat.call_args.args[1]
        return result

    def test_rate_limit(self):
        with patch.object(loop.time, "sleep") as sleep, \
             patch.object(loop.time, "monotonic", side_effect=[0,60,60,180,180,187]):
            result = self.run_agent([rejected(), rejected(), rejected("7"), ("DONE", 18)],
                                    [(0, "passed")])
        self.assertEqual(result, ("done", 1, 18))
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [60,120,7])
        self.assertEqual([e["wait_seconds"] for e in self.events[:-1]], [60,120,7])
        self.assertTrue(all(e["tokens"] == 0 for e in self.events[:-1]))

    def test_wait_bounded_by_deadline(self):
        with patch.object(loop.time, "sleep") as sleep, patch.object(loop.time, "time", return_value=0):
            self.assertEqual(self.run_agent([rejected("1800")], []), ("time", 1, 0))
        sleep.assert_called_once_with(loop.MAX_SECONDS)

    def test_done_rechecked_and_failure_sent_back(self):
        result = self.run_agent([("DONE", 7), ("DONE", 9)],
                                [(1, "AssertionError: missing value"), (0, "passed")])
        self.assertEqual(result, ("done", 2, 16))
        self.assertEqual(self.commands, ["pytest original"] * 2)
        self.assertIn("exit 1\nAssertionError: missing value", self.messages[-1]["content"])
        self.assertEqual([e["exit"] for e in self.events], [1, 0])

    def test_preflight_rejects_wrong_environment_before_chat(self):
        task = {"test": "python -m pytest -q", "baseline": ["t.py::test_a"]}
        for result in [(0, "1 passed"), (4, "ImportError"),
                       (1, "t.py::test_b FAILED [100%]\n1 failed in 0.1s"),
                       (1, "t.py::test_a FAILED [100%]\n1 failed, 1 error in 0.1s")]:
            events = []
            with patch.object(loop, "chat") as chat, patch.object(loop, "sh", return_value=result):
                self.assertEqual(loop.agent("fake", task, "box", events.append, 1),
                                 ("environment error", 0, 0))
                chat.assert_not_called()
                self.assertEqual(events[0]["status"], "environment error")

    def test_matching_preflight_then_done(self):
        task = {"test": "python -m pytest -q", "baseline": ["t.py::test_a[x y]"]}
        baseline = "t.py::test_a[x y] FAILED [100%]\n1 failed in 0.2s"
        with patch.object(loop, "chat", return_value=("DONE", 8)), \
             patch.object(loop, "sh", side_effect=[(1, baseline), (0, "1 passed")]) as shell:
            self.assertEqual(loop.agent("fake", task, "box", lambda e: None, 1), ("done", 1, 8))
            self.assertEqual([c.args[0][2] for c in shell.call_args_list], ["box", "box"])

    def test_subtest_failures_use_parent_name_and_count(self):
        out = ("SUBFAILED(a=1) t.py::test_a - AssertionError\n"
               "SUBFAILED(a=2) t.py::test_a - AssertionError\n2 failed")
        self.assertEqual(loop.failure_names(1, out), ["t.py::test_a"])
        self.assertEqual(loop.failure_names(1, out.replace("2 failed", "3 failed")), [])
