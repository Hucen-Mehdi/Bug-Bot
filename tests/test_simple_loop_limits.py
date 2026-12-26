import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import simple_loop as loop


def rejected(after=None):
    headers = {} if after is None else {"Retry-After": after}
    return HTTPError("https://example.invalid", 429, "limited", headers, None)


class LoopTests(unittest.TestCase):
    def setUp(self):
        self.state = self.enterContext(patch.object(loop, "source_state", return_value="original"))

    def run_agent(self, replies, results, **kwargs):
        self.events = []
        with patch.object(loop, "preflight", return_value=True), \
             patch.object(loop, "chat", side_effect=replies) as chat, \
             patch.object(loop, "sh", side_effect=results) as shell:
            result = loop.agent("fake", {"test": "pytest original"}, "box",
                                self.events.append, 1, **kwargs)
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

    def test_one_reminder_on_tenth_request(self):
        self.run_agent([("read", 5)] * 9 + [("read", 110000), ("DONE", 1)],
                       [(0, "pass")], cost_cap=0.20)
        events = [e for e in self.events if e.get("event") == "edit_reminder"]
        self.assertEqual([e["after_step"] for e in events], [9])
        self.assertEqual(sum(m["content"] == loop.REMINDER for m in self.messages), 1)

    def test_half_cost_first_even_with_few_tokens(self):
        cost = iter([0, .099, .1, .12])
        self.run_agent([("read", 5)] * 3 + [("DONE", 1)], [(0, "pass")],
                       cost_cap=.20, cost_used=lambda: next(cost))
        self.assertEqual([e["after_step"] for e in self.events
                          if e.get("event") == "edit_reminder"], [2])

    def test_flat_rate_half_cost(self):
        self.run_agent([("read", 50000), ("DONE", 1)], [(0, "pass")], cost_cap=.10)
        self.assertEqual(self.events[1]["after_step"], 1)

    def test_source_edit_suppresses_reminder(self):
        self.state.side_effect = ["original", "changed"]
        self.run_agent([("```bash\nedit\n```", 100000)] + [("read", 1)] * 9 +
                       [("DONE", 1)], [(0, ""), (0, "pass")], cost_cap=.20)
        self.assertEqual(self.events[0]["event"], "first_source_edit")
        self.assertFalse(any(m["content"] == loop.REMINDER for m in self.messages))

    def test_cost_guard_reserves_input_and_limits_output(self):
        events = []
        def limit(spent):
            return loop.output_allowance(100000000, spent, 16807, 1320, 3960,
                                         6000, 900, events.append, 1000000)
        self.assertEqual(limit(73467416), 0)
        self.assertEqual(events[0]["affordable_output"], 845)
        self.assertEqual(limit(0), 6000)
        self.assertEqual(limit(70000000), 1720)

    def test_go_names_and_build_failure(self):
        task = {"language": "go", "test": "go test ."}
        self.assertEqual(loop.check_command(task), task["test"])
        out = "--- FAIL: TestA (0s)\n    --- FAIL: TestA/sub (0s)\n"
        self.assertEqual(loop.named_failures(task, 1, out), ["TestA", "TestA/sub"])
        self.assertFalse(loop.named_failures(task, 1, out + "[build failed]"))

    def test_prepared_path(self):
        with patch.object(loop, "must", return_value="/bin:/installed/bin"):
            self.assertIn("PATH=/bin:/installed/bin", loop.prepared_env("sha256:abc"))
