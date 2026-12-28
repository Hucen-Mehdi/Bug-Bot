import io
import json
from unittest.mock import patch

import pytest
import simple_loop as s


def test_console_and_ansi():
    with patch("sys.stdout", io.TextIOWrapper(io.BytesIO(), encoding="cp1252")):
        s.progress_line(3, 1, "echo ⟪漢字⟫")
    raw = "\033[31ma.py::test_one FAILED [ 50%]\033[0m\n\033[31m1 failed\033[0m"
    assert s.failure_names(1, raw) == ["a.py::test_one"]
    assert not s.failure_names(1, raw + ", 1 error")


def test_unittest_requires_original_cases():
    t = {"test": "python -m unittest sample.Tests", "language": "python"}
    assert s.check_command(t) == "python -m unittest -v sample.Tests"
    report = "FAIL: test_bad (sample.Tests.test_bad)\nRan 1 test in 0.01s\nFAILED (failures=1)"
    t["baseline"] = s.named_failures(t, 1, report)
    assert t["baseline"] == ["test_bad (sample.Tests.test_bad)"]
    green = "test_bad (sample.Tests.test_bad) ... ok\nRan 1 test in 0.01s\nOK"
    assert s.verified(t, 0, green)
    assert not s.verified(t, 0, green.replace("bad", "other"))
    assert not s.verified(t, 0, "Ran 0 tests in 0.01s\nOK")


@pytest.mark.parametrize("cmd,dash", [("npx ava sample.js","- "),("node sample.js","")])
def test_flat_tap(cmd, dash):
    task = {"language":"javascript","test":cmd}
    text = f"TAP version 13\nok 1 {dash}first\nnot ok 2 {dash}second\n1..2\n"
    assert s.javascript_cases(task, 1, text) == (["2 - second"],["1 - first"])
    assert s.javascript_cases(task, 0, text) == ([],[])
    assert s.javascript_cases(task, 1, text.replace("1..2","1..3")) == ([],[])


def test_incomplete_recovery_budget(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY","fake")
    monkeypatch.delenv("BUGBOT_DEEPSEEK_TRANSPORT",raising=False)
    b = s.DeepSeekBudget(.20, lambda e: None)
    limits = []
    def fake(req, timeout):
        maximum = json.loads(req.data)["max_tokens"]
        limits.append(maximum)
        return dict(choices=[dict(finish_reason="length",message={"content":"partial"})],
                    usage=dict(prompt_tokens=50,completion_tokens=maximum,total_tokens=maximum+50))
    with patch.object(s,"timed_json",side_effect=fake):
        for _ in range(2):
            assert b.request([dict(role="user", content="fix")],90)[2]
    assert limits[1] > limits[0] and b.spent <= b.cap

@pytest.mark.parametrize("rc,out,reason", [
    (0, "PASS", "not_reproduced"),
    (1, "Error: Cannot find module 'missing'", "dependency"),
    (124, "TIMEOUT", "timeout"),
    (1, "unrecognized", "unrecognized_report"),
])
def test_preflight_classifies_without_call(rc, out, reason):
    events = []
    with patch.object(s,"sh",return_value=(rc,out)), patch.object(s,"timed_json") as api:
        result = s.agent("deepseek-v4-pro", {"test":"pytest", "baseline":["T"]},
                         "box", events.append, 1)
        assert result[1:] == (0,0) and events[-1]["reason"] == reason
        api.assert_not_called()


def test_tap_inconsistent_counts():
    task = {"language":"javascript", "test":"node run.js"}
    out = "TAP version 13\nok 1 works\n1..1\n# fail 1\n"
    assert s.javascript_cases(task, 0, out) == ([], [])
