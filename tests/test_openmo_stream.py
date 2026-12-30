import json
from types import SimpleNamespace
from unittest.mock import patch
import pytest
import openmo_stream as stream


def packet(text="", finish=None):
    return b"data: " + json.dumps({"model":"test", "choices":[{"delta":{"content":text},
        "finish_reason":finish}]}).encode() + b"\n\n"


usage = b'data: {"choices":[],"usage":{"prompt_tokens":7,"completion_tokens":9,"total_tokens":16}}\n\n'
done = b'data: [DONE]\n\n'


@pytest.mark.parametrize("data", [b"", b"gateway timeout!", packet("partial"),
    packet("DONE","stop")+done, packet("DONE","stop")+usage, b"data: {bad}\n",
    packet("DONE","stop")+packet("more")+usage+done])
def test_incomplete_or_malformed(data):
    with pytest.raises(stream.StreamError):
        stream.decode_stream(data, "test")


def test_stream_and_cost(monkeypatch):
    monkeypatch.setenv("OPENMO_API_KEY","test-secret")
    raw = b": keepalive\n\n"+packet("DO")+packet("NE","stop")+usage+done
    with patch.object(stream.subprocess,"run",return_value=SimpleNamespace(
            returncode=0,stdout=raw+b"\n200")) as curl:
        result = stream.send({"model":"test"},30)
        assert "test-secret" not in str(curl.call_args.args)
        assert result["choices"][0]["message"]["content"] == "DONE"
        assert result["usage"]["total_tokens"] == 16
    with pytest.raises(stream.StreamError):
        stream.decode_stream(raw,"another")

def test_stream_uses_budget_and_keeps_latest_check(monkeypatch):
    import simple_loop as s
    monkeypatch.setenv("BUGBOT_DEEPSEEK_TRANSPORT","openmo-stream")
    monkeypatch.delenv("DEEPSEEK_API_KEY",raising=False)
    b = s.DeepSeekBudget(.2, lambda e: None)
    history = [{"role":"system","content":"fix"},{"role":"user","content":"{}"},
               {"role":"user","content":"Full suite: improved. Remaining targets: failed X"}]
    history.extend({"role":"user","content":"read"} for _ in range(8))
    assert "failed X" in str(s.compact_fixer(history,600))
    with patch.object(stream,"send",side_effect=stream.StreamError("missing usage")):
        with pytest.raises(stream.StreamError):
            b.request(history,40)
    assert 0 < b.held == b.spent <= b.cap


@pytest.mark.parametrize("raw,upstream", [
    (b'{"error":{"message":"Upstream rejected this request"}}', True),
    (b'{"error":{"message":"sensitive debug details"}}', False),
    (b'not JSON', False),
])
def test_rejection_is_not_a_timeout(raw, upstream, monkeypatch):
    import simple_loop as sl
    monkeypatch.setenv("OPENMO_API_KEY", "offline")
    events = []
    budget = sl.DeepSeekBudget(.20, events.append, stream.send)
    with patch.object(stream.subprocess, "run", return_value=SimpleNamespace(
            returncode=0, stdout=raw+b"\n400")) as curl:
        with pytest.raises(stream.RequestRejected) as err:
            budget.request([dict(role="user", content="test")], 10)
        assert err.value.upstream is upstream
        assert curl.call_count == 1
    assert events[-1]["event"] == "request_rejected"
    assert "sensitive" not in str(err.value) + str(events)
    assert budget.timeouts == 0 and 0 < budget.held == budget.spent <= budget.cap


def test_json_contract_only_for_structured_calls():
    import simple_loop as sl
    calls = []
    def fake(payload, timeout):
        calls.append(payload)
        return stream.decode_stream(packet("{}", "stop")+usage+done, "test")
    budget = sl.DeepSeekBudget(.20, lambda _: None, fake)
    for prompt in (sl.INVESTIGATE, sl.FIX):
        budget.request([dict(role="system", content=prompt)], 20)
    budget.request([dict(role="user", content="return JSON")], 20, json_object=True)
    assert [c.get("response_format") for c in calls] == [
        {"type": "json_object"}, None, {"type": "json_object"}]
    assert all(c["reasoning_effort"] == "high" for c in calls)


@pytest.mark.parametrize("mode", ["success", "malformed", "reject", "deadline", "cap"])
def test_bounded_recovery(mode):
    import simple_loop as sl
    events, calls = [], []
    def fake(payload, timeout):
        calls.append(payload)
        if len(calls) == 1 or mode == "reject":
            raise stream.RequestRejected(b'{"error":{"message":"Upstream rejected this request"}}')
        reply = '{"reply":"DONE"}' if mode == "success" else '{"wrong":"DONE"}'
        return stream.decode_stream(packet(reply, "stop")+usage+done, "test")
    budget = sl.DeepSeekBudget(.2, events.append, fake)
    msgs = [dict(role="system", content=sl.FIX), dict(role="user", content="evidence")]
    if mode == "cap":
        budget.spent = budget.cap - 17000000
    with patch.object(sl, "deepseek_rates", return_value=(660,22,1980)):
        if mode in ("reject", "deadline"):
            with pytest.raises(stream.RequestRejected):
                budget.request(msgs, 10 if mode == "deadline" else 80)
        else:
            result = budget.request(msgs, 80)
            expected = {"success": ("DONE",16,False), "malformed": ("",16,True), "cap": None}
            assert result == expected[mode]
    assert 0 < budget.held <= budget.spent <= budget.cap
    assert msgs[0]["content"] == sl.FIX
    assert len(calls) == (1 if mode in ("deadline","cap") else 2)
    if len(calls) == 2:
        assert calls[1]["response_format"] == {"type":"json_object"}
        assert calls[1]["messages"] != calls[0]["messages"]


@pytest.mark.parametrize("rc,code,repeat", [(6,b"000",True),(28,b"200",False),(0,b"502",False)])
def test_only_retry_unsent_dns(monkeypatch, rc, code, repeat):
    monkeypatch.setenv("OPENMO_API_KEY", "dummy")
    first = SimpleNamespace(returncode=rc, stdout=b"\n"+code)
    ok = SimpleNamespace(returncode=0, stdout=packet("DONE","stop")+usage+done+b"\n200")
    with patch.object(stream.subprocess, "run", side_effect=[first,ok]) as send, patch.object(stream.time,"sleep"):
        if repeat:
            assert stream.send({"model":"test"},20)["usage"]["total_tokens"] == 16
        else:
            with pytest.raises(stream.StreamError):
                stream.send({"model":"test"},20)
        assert send.call_count == 1+int(repeat)


def test_persistent_dns_stops(monkeypatch):
    monkeypatch.setenv("OPENMO_API_KEY", "dummy")
    with patch.object(stream.subprocess,"run",return_value=SimpleNamespace(returncode=6,stdout=b"\n000")) as send, patch.object(stream.time,"sleep"):
        with pytest.raises(ConnectionError):
            stream.send({"model":"test"},20)
        assert send.call_count == 2
