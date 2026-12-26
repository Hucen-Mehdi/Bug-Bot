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
         patch.object(sl.urllib.request, "urlopen", side_effect=[fake('{"tools":[]}'), fake("```bash\npartial\n```", "length"), fake("DONE")]) as api:
        result = sl.agent("deepseek-v4-pro", {"test":"original"}, "box", events.append, 1)
    assert result == ("done", 3, 18900)
    assert sh.call_count == 1 and sh.call_args.args[0][-1] == "original"
    limits = [json.loads(c.args[0].data)["max_tokens"] for c in api.call_args_list]
    assert 6000 < limits[2] < limits[1] and limits[0] < limits[1]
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

def test_separate_fixer_receives_evidence_and_reserve():
    events = []
    def preflight(task, box, log):
        log(dict(event="preflight", actual=["case"], output="AssertionError expected 3"))
        return True
    plan = json.dumps(dict(findings="bad branch", tools=[dict(path="f.py", start=1, end=5)]))
    with patch.dict(sl.os.environ, DEEPSEEK_API_KEY="fake"), patch.object(sl, "preflight", preflight), \
         patch.object(sl,"source_state",side_effect=["before","after"]), \
         patch.object(sl,"sh",side_effect=[(0,"def broken():"),(0,"edited"),(0,"passed")]) as shell, \
         patch.object(sl,"deepseek_rates",return_value=(1320,44,3960)), \
         patch.object(sl.urllib.request,"urlopen",side_effect=[
             fake(plan),fake('{"findings":"bad branch","tools":[]}'),
             fake("```bash\nedit\n```"),fake("DONE")]) as api:
        result=sl.agent("deepseek-v4-pro",{"test":"pytest"},"box",events.append,1)
    assert result[0]=="done"
    req=[json.loads(c.args[0].data) for c in api.call_args_list]
    assert req[0]["max_tokens"]*3960 <= 60000000
    assert req[2]["messages"][0]["content"]==sl.FIX and len(req[2]["messages"])==2
    packet=json.loads(req[2]["messages"][1]["content"])
    assert packet["findings"]=="bad branch" and packet["excerpts"][0]["result"]=="def broken():"
    assert packet["failures"]==["case"] and "AssertionError" in packet["traceback"]
    assert next(e for e in events if e.get("event")=="fixer_handoff")["remaining_nano"]>=140000000
    assert shell.call_args_list[0].args[0][3]=="sed"


def test_investigator_cannot_execute_shell_or_exceed_six_turns():
    with patch.object(sl, "sh") as shell:
        assert "Invalid" in sl.inspect_source("box",{"path":"../x","cmd":"edit"})
        shell.assert_not_called()
    from unittest.mock import Mock
    budget=Mock(cap=200000000,spent=0)
    budget.request.return_value=('{"tools":[{"cmd":"write"}]}',10,False)
    assert sl.investigate(budget,"box",{"excerpts":[]},lambda:100,lambda e:None)[:2]==(6,60)
    assert budget.request.call_count==6
    assert all(c.kwargs["ceiling"]==60000000 for c in budget.request.call_args_list)
