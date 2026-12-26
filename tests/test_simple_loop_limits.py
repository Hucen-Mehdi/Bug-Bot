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
        with patch.object(loop, "chat", side_effect=replies) as chat, \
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
