import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import simple_loop as s


@pytest.mark.parametrize("reply", [json.JSONDecodeError("invalid", "", 0), {"choices": []}])
def test_invalid_investigation_transfers_to_fixer(monkeypatch, reply):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fake")
    events = []
    ok = dict(usage=dict(prompt_tokens=40, completion_tokens=3, total_tokens=43),
              choices=[dict(message={"content":"DONE"}, finish_reason="stop")])
    with patch.object(s, "preflight", return_value=True), patch.object(s,"source_state",return_value="same"), \
         patch.object(s, "timed_json", side_effect=[reply, ok]) as provider, \
         patch.object(s, "sh", return_value=(0, "pass")) as shell:
        result = s.agent("deepseek-v4-pro", {"test":"pytest"}, "box", events.append, 1)
    assert result[0] == "done" and provider.call_count == 2 and shell.call_count == 1
    assert 0 < next(e["held_nano"] for e in events if "held_nano" in e) < 60000000
    assert any(e.get("event") == "investigation_handoff" for e in events)


def test_overlapping_reads_and_reset():
    p = s.RepairProgress({})
    assert [p.observe(f"sed -n '{i},50p' a.go", False) for i in range(3)] == [False,False,True]
    assert not p.observe("edit", True)
    assert not p.observe("grep foo a.go", False)


def test_partial_and_bounded_extension():
    p = s.RepairProgress(dict(baseline=["a","b"], passing=["c"]))
    assert p.assess(["a"], ["b","c"], 36) == "improved"
    assert p.assess(["b"], ["a","c"], 37) == "regression"
    assert p.assess([], ["a","b"], 38) == "regression"
    assert p.remaining == {"a"}
    b = SimpleNamespace(cap=200000000, spent=100000000)
    assert p.extension(40,300,b) == 8
    assert p.extension(40,10,b) == p.extension(50,300,b) == 0
    b.spent = 198000000
    assert p.extension(40,300,b) == 0
