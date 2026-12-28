"""Bounded OpenAI-compatible OpenMo streaming transport, opt-in only."""
import json
import os
import subprocess


class RequestRejected(Exception):
    """A complete OpenMo HTTP 400 response. Do not retry as a timeout."""

    def __init__(self, raw):
        self.upstream = False
        try:
            self.upstream = json.loads(raw)["error"]["message"] == "Upstream rejected this request"
        except (ValueError, KeyError, TypeError):
            pass
        super().__init__("OpenMo HTTP 400: " + ("upstream rejected request" if self.upstream else "bad request"))


class StreamError(TimeoutError):
    """Missing or invalid response with possible billable usage."""


def decode_stream(raw, model):
    parts, finish, usage = [], None, None
    done = False
    try:
        for line in raw.decode("utf-8").splitlines():
            if not line.strip() or line.startswith(":"):
                continue
            if not line.startswith("data:") or done:
                raise StreamError("Unexpected stream framing")
            payload = line[5:].strip()
            if payload == "[DONE]":
                done = True
                continue
            chunk = json.loads(payload)
            if "error" in chunk or chunk.get("model", model) != model:
                raise StreamError("Model mismatch or upstream error")
            if chunk.get("usage") is not None:
                usage = chunk["usage"]
            for choice in chunk.get("choices", []):
                if choice.get("index", 0) != 0 or finish is not None:
                    raise StreamError("Unexpected choice or extra content")
                content = choice["delta"].get("content")
                if content is not None:
                    if not isinstance(content, str):
                        raise StreamError("Invalid content")
                    parts.append(content)
                finish = choice.get("finish_reason")
    except (ValueError, KeyError, AttributeError, TypeError) as exc:
        raise StreamError("Malformed stream") from exc
    if not done or finish not in ("stop", "length") or not usage:
        raise StreamError("Incomplete stream or missing usage")
    return {"model": model, "usage": usage, "choices": [
        {"message": {"content": "".join(parts)}, "finish_reason": finish}]}


def send(body, timeout):
    key = os.environ["OPENMO_API_KEY"].strip()
    if not key or any(ch in key for ch in '\r\n"\\'):
        raise ValueError("Invalid API key")
    payload = dict(body, stream=True, stream_options={"include_usage": True})
    config = ('header = "Authorization: Bearer ' + key + '"\n'
              'header = "Content-Type: application/json"\n'
              'data = ' + json.dumps(json.dumps(payload)) + '\n')
    try:
        proc = subprocess.run(
            ["curl", "-q", "-sS", "--max-time", str(timeout), "--config", "-",
             "--write-out", "\n%{http_code}", "https://openmo.dev/v1/chat/completions"],
            input=config.encode(), capture_output=True, timeout=timeout + 2)
    except subprocess.TimeoutExpired as exc:
        raise StreamError("Streaming deadline reached") from exc
    raw, _, status = proc.stdout.rpartition(b"\n")
    if not proc.returncode and status == b"400":
        raise RequestRejected(raw)
    if proc.returncode or status != b"200":
        raise StreamError(f"HTTP {status[:3]!r}, curl {proc.returncode}, bytes {len(raw)}")
    return decode_stream(raw, payload["model"])
