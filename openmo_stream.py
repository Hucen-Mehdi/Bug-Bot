"""Bounded OpenAI-compatible OpenMo streaming transport, opt-in only."""
import json
import os
import subprocess
import time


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


def redact(raw):
    """Local evidence excludes credentials even if the server echoes them."""
    for name, value in os.environ.items():
        if name.upper().endswith(("_KEY", "_TOKEN", "_PASSWORD", "_SECRET")) and value.strip():
            raw = raw.replace(value.strip().encode(), b"[REDACTED]")
    return raw


def send(body, timeout, *, trace=None):
    payload = dict(body, stream=True, stream_options={"include_usage": True})
    return exchange(payload, timeout, trace=trace)


def exchange(payload, timeout, *, trace=None):
    """Send the exact JSON payload, keeping authentication outside the trace."""
    wire = json.dumps(payload)
    if trace is not None:
        trace("payload.json", redact(wire.encode()))
    key = os.environ["OPENMO_API_KEY"].strip()
    if not key or any(ch in key for ch in '\r\n"\\'):
        raise ValueError("Invalid API key")
    config = ('header = "Authorization: Bearer ' + key + '"\n'
              'header = "Content-Type: application/json"\n'
              'data = ' + json.dumps(wire) + '\n')
    deadline = time.monotonic()+timeout
    for attempt in range(2):
        left = deadline-time.monotonic()
        if left <= 0:
            raise StreamError("Streaming deadline reached")
        try:
            proc = subprocess.run(
                ["curl", "-q", "-sS", "--max-time", str(left), "--config", "-",
                 "--write-out", "\n%{http_code}", "https://openmo.dev/v1/chat/completions"],
                input=config.encode(), capture_output=True, timeout=left + 2)
        except subprocess.TimeoutExpired as exc:
            if trace is not None:
                trace("partial.bin", redact(exc.stdout or b""))
            raise StreamError("Streaming deadline reached") from exc
        raw, _, status = proc.stdout.rpartition(b"\n")
        # Only DNS resolution failure before transmission is safe to repeat here.
        if proc.returncode != 6 or raw or status != b"000":
            break
        if attempt or deadline-time.monotonic() <= 6:
            if trace:
                trace("status.txt", status)
            raise ConnectionError("OpenMo DNS unavailable before transmission")
        if trace:
            trace("dns-retry.txt", b"curl 6, no HTTP response")
        time.sleep(5)
    if trace is not None:
        trace("status.txt", status[:3])
        if proc.returncode or status != b"200":
            trace("error.bin", redact(raw if status else proc.stdout))
    if not proc.returncode and status == b"400":
        raise RequestRejected(raw)
    if proc.returncode or status != b"200":
        raise StreamError(f"HTTP {status[:3]!r}, curl {proc.returncode}, bytes {len(raw)}")
    try:
        if payload.get("stream"):
            return decode_stream(raw, payload["model"])
        response = json.loads(raw)
        if response.get("model") != payload["model"] or "error" in response:
            raise StreamError("Unexpected response model or error")
        return response
    except (ValueError, AttributeError, StreamError):
        if trace is not None:
            trace("error.bin", redact(raw))
        raise
