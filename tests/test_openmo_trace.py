import json
from types import SimpleNamespace

import pytest

import openmo_stream as stream
from bugbot.production import Run


@pytest.mark.parametrize("status", [400, 503])
def test_error_trace(monkeypatch, tmp_path, status):
    monkeypatch.setenv("OPENMO_API_KEY", "fake-private-key")
    body = b'{"error":{"message":"rejected fake-private-key","code":42}}'
    monkeypatch.setattr(stream.subprocess, "run", lambda *a, **kw: SimpleNamespace(
        stdout=body+b"\n"+str(status).encode(), returncode=0))
    with pytest.raises(stream.RequestRejected if status == 400 else stream.StreamError):
        Run(tmp_path, .20).traced_request(dict(model="test"), 10)
    assert (tmp_path/"request-0-error.bin").read_bytes() == body.replace(b"fake-private-key", b"[REDACTED]")
    assert json.loads((tmp_path/"request-0-payload.json").read_bytes()) == {
        "model": "test", "stream": True, "stream_options": {"include_usage": True}}
    assert all(b"fake-private-key" not in f.read_bytes() for f in tmp_path.iterdir())


def test_plain_control(monkeypatch):
    monkeypatch.setenv("OPENMO_API_KEY", "fake-secret")
    def fake(*args, **kw):
        assert b"stream_options" not in kw["input"]
        return SimpleNamespace(stdout=b'{"model":"test"}\n200', returncode=0)
    monkeypatch.setattr(stream.subprocess, "run", fake)
    assert stream.exchange({"model": "test"}, 5) == {"model": "test"}
