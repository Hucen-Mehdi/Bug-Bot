import json
from unittest.mock import patch

import pytest
import simple_loop as sl


def test_failure_groups_preserve_all_raw_cases():
    names = ["A/" + str(n) for n in range(680)] + ["B/x", "B/y"]
    before = names.copy()
    summary = sl.failure_summary(names)
    assert names == before and summary["total"] == 682
    assert [g["count"] for g in summary["sample"]] == [680, 2]
    assert len(json.dumps(summary)) < 300
    assert sl.failure_summary(["single"]) == ["single"]
    diagnostics = sl.go_diagnostics("file_test.go:42: mismatch\n  expected: x\n  actual: y\n" * 100)
    assert diagnostics.count("expected: x") == 1 and "actual: y" in diagnostics


def test_sequential_allocation_rolls_over_only_unspent_money():
    assert sl.allocate_cap(.10, 2) == .05
    assert sl.allocate_cap(.10, 1, prior=[{"usd": .03, "reserved": .01}]) == .06
    assert sl.allocate_cap(.10, 1, prior=[{"estimated_cost_usd": .03, "held_usd": .01}]) == .06
    assert sl.allocate_cap(5, 1) == .20
    assert sl.allocate_cap(.1, 1, .035) == .035
    assert sl.allocate_cap(.02, 1, prior=[{"usd": .03}]) == 0
    for bad in [{}, {"usd": -.1}, {"usd": .01, "stop":"api_error"}]:
        with pytest.raises(ValueError):
            sl.allocate_cap(.1, 1, prior=[bad])


def test_compaction_keeps_feedback_and_reprices_cold():
    messages = [dict(role="system", content="fix"), dict(role="user", content=json.dumps(
        dict(failures=["T"], excerpts=[{"result": "x"*5000}], traceback="trace")))]
    for n in range(8):
        messages.extend([dict(role="assistant", content="inspect"),
                         dict(role="user", content="exit 1\nfailed Y" if n == 2 else "exit 0\n"+"z"*4500)])
    messages.append(dict(role="user", content="latest feedback"))
    b = sl.DeepSeekBudget(.05, lambda e: None)
    b.prefix, b.prompt_tokens = messages[:2], 100
    smaller = sl.compact_fixer(messages, 1200)
    assert "failed Y" in str(smaller) and smaller[-1] == messages[-1]
    assert "trace" in smaller[1]["content"] and "T" in smaller[1]["content"]
    assert b.input_bound(smaller) > len(json.dumps(smaller))
    assert b.input_bound(smaller) < b.input_bound(messages)


@pytest.mark.parametrize("rates", [(660,22,1980),(1320,44,3960)])
def test_budget_invariants_without_network(monkeypatch, rates):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fake")
    with patch.object(sl, "deepseek_rates", return_value=rates), \
         patch.object(sl, "timed_json", side_effect=TimeoutError) as api:
        for cap in [0, .002, .008, .015, .05, .068274891, .20, 1]:
            events = []
            b = sl.DeepSeekBudget(cap, events.append)
            for size in (512, 5000, 20000):
                before = b.spent
                api.reset_mock()
                try:
                    assert b.request([dict(role="user", content="x"*size)], 60) is None
                    api.assert_not_called()
                except TimeoutError:
                    request = json.loads(api.call_args.args[0].data)
                    assert request["max_tokens"] >= 2048
                    assert request["reasoning_effort"] == "high"
                    assert before + events[-1]["held_nano"] == b.spent
                assert b.spent == b.held <= b.cap <= 200000000
