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
