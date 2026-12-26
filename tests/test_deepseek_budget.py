import io
import json
from unittest.mock import patch
import simple_loop as sl


def fake(text, finish="stop", n=6000):
    return io.BytesIO(json.dumps(dict(usage=dict(prompt_tokens=300, completion_tokens=n,
        total_tokens=300+n), choices=[dict(message=dict(content=text), finish_reason=finish)])).encode())


def test_budget_and_incomplete():
    events = []
    with patch.dict(sl.os.environ, DEEPSEEK_API_KEY="fake"), patch.object(sl, "preflight", return_value=True), \
         patch.object(sl, "source_state", return_value="original"), patch.object(sl, "sh", return_value=(0, "pass")) as sh, \
         patch.object(sl.urllib.request, "urlopen", side_effect=[fake("```bash\npartial\n```", "length"), fake("DONE")]) as api:
        result = sl.agent("deepseek-v4-pro", {"test":"original"}, "box", events.append, 1)
    assert result == ("done", 2, 12600)
    assert sh.call_count == 1 and sh.call_args.args[0][-1] == "original"
    limits = [json.loads(c.args[0].data)["max_tokens"] for c in api.call_args_list]
    assert 6000 < limits[1] < limits[0]
    assert sum(e["event"] == "incomplete" for e in events if "event" in e) == 1


def test_budget_boundary():
    for rates in ((660,22,1980),(1320,44,3960)):
        b = sl.DeepSeekBudget(2, lambda e: None)
        assert b.cap == 200000000
        b.spent = b.cap - 1000000
        with patch.object(sl.urllib.request, "urlopen") as api, patch.object(sl, "deepseek_rates", return_value=rates):
            assert b.request([], 40) is None
            api.assert_not_called()


def test_peak_transition():
    import calendar
    t = calendar.timegm((2026,12,28,0,59,0))
    assert sl.deepseek_rates(t)[2] == 3960
    assert sl.deepseek_rates(t-600)[2] == 1980
