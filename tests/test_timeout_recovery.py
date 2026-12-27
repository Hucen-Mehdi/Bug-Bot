import io
import json
from threading import Event
from unittest.mock import patch
from urllib.error import URLError

import pytest
import simple_loop as sl


def response(text):
    body = {"usage": {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
            "choices": [{"message": {"content": text}, "finish_reason": "stop"}]}
    return io.BytesIO(json.dumps(body).encode())


def test_wall_deadline_discards_late_reply():
    gate = Event()
    def slow(*args, **kwargs):
        gate.wait(2)
        return response("late")
    try:
        with patch.object(sl.urllib.request, "urlopen", side_effect=slow):
            with pytest.raises(TimeoutError):
                sl.timed_json(None, .05)
    finally:
        gate.set()


@pytest.mark.parametrize("twice", [False, True])
def test_bounded_recovery(twice, monkeypatch):
    events = []
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fake")
    replies = [response('{"tools":[]}'), URLError(TimeoutError()),
               TimeoutError() if twice else response("DONE")]
    with patch.object(sl, "preflight", return_value=True), patch.object(sl, "source_state", return_value="x"), \
         patch.object(sl, "sh", return_value=(0, "passed")) as shell, \
         patch.object(sl.urllib.request,"urlopen",side_effect=replies) as api, \
         patch.object(sl, "deepseek_rates", return_value=(1320,44,3960)):
        reason, steps, _ = sl.agent("deepseek-v4-pro", {"test":"pytest"}, "box", events.append, 1)
    assert reason == ("api_error" if twice else "done")
    assert steps == api.call_count == 3
    assert shell.call_count == int(not twice)
    assert any("timed out" in m["content"] for m in json.loads(api.call_args.args[0].data)["messages"])
    held = sum(e.get("held_nano", 0) for e in events)
    assert 0 < held < 200000000
    assert sum(e.get("event") == "timeout_recovery" for e in events) == 1
    assert all(e.get("remaining_nano", 0) >= 0 for e in events)


def test_no_room_after_timeout(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fake")
    b = sl.DeepSeekBudget(.002, lambda e:None)
    with patch.object(sl.urllib.request, "urlopen", side_effect=TimeoutError()) as api:
        with pytest.raises(TimeoutError):
            b.request([], 10)
        assert b.request([], 10) is None
        assert api.call_count == 1


def test_failure_evidence_handoff():
    task = dict(language="go", baseline=["TestTarget"], passing=["TestOther"])
    out = "--- PASS: TestTarget (0s)\n" + "noise\n"*5000 + "    check.go:23: wrong value\n--- FAIL: TestOther (0s)"
    data = sl.regression_feedback(task, "patch", out)
    assert data["regressions"] == ["TestOther"]
    assert "wrong value" in data["diagnostics"]
    assert data["previously_fixed"] == ["TestTarget"]
    with patch.object(sl.DeepSeekBudget, "request", return_value=None):
        _, _, messages = sl.investigate(sl.DeepSeekBudget(.20, print), "box",
            {"excerpts": [], "prior_attempt": data}, lambda:100, lambda e:None)
    assert json.loads(messages[1]["content"])["prior_attempt"] == data
