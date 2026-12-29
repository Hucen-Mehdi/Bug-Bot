"""Provider I/O and response validation."""
import json
import os
import time
import urllib.request
from concurrent.futures import Future
from threading import Thread
from email.utils import parsedate_to_datetime

URL = "https://integrate.api.nvidia.com/v1/chat/completions"


def chat(model, messages, timeout):
    """Stream one reply. Returns (text, total_tokens or None)."""
    body = {"model": model, "messages": messages, "temperature": 0.2, "max_tokens": 8000,
            "stream": True, "stream_options": {"include_usage": True},
            "chat_template_kwargs": {"enable_thinking": False}}
    req = urllib.request.Request(URL, json.dumps(body).encode(), {
        "Authorization": "Bearer " + os.environ["NVIDIA_API_KEY"],
        "Content-Type": "application/json"})
    text, tokens, start = [], None, time.time()
    with urllib.request.urlopen(req, timeout=120) as response:
        for raw in response:
            if time.time() - start > timeout:
                raise TimeoutError("model reply exceeded time limit")
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:") or line.endswith("[DONE]"):
                continue
            chunk = json.loads(line[5:])
            if chunk.get("usage"):
                tokens = chunk["usage"].get("total_tokens")
            for choice in chunk.get("choices") or []:
                text.append((choice.get("delta") or {}).get("content") or "")
    return "".join(text), tokens


def rate_limit_delay(error, fallback):
    value = (error.headers or {}).get("Retry-After", "").strip()
    if value.isascii() and value.isdecimal():
        return int(value)
    try:
        return max(0, parsedate_to_datetime(value).timestamp() - time.time())
    except (ValueError, TypeError, OverflowError, OSError):
        return fallback


def timed_json(request, timeout):
    """Bound the whole response, including a slow trickle of bytes."""
    future = Future()

    def receive():
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                future.set_result(json.load(response))
        except Exception as exc:
            if isinstance(getattr(exc, "reason", exc), TimeoutError):
                exc = TimeoutError("provider timeout")
            future.set_exception(exc)

    Thread(target=receive, daemon=True).start()
    return future.result(timeout=timeout)


class InvalidReply(TimeoutError):
    """An unreadable response has unknown usage, like a lost response."""


def validate_reply(data):
    try:
        choice = data["choices"][0]
        usage = data["usage"]
        counts = [usage[k] for k in ("prompt_tokens", "completion_tokens", "total_tokens")]
        if (not all(type(n) is int and n >= 0 for n in counts)
                or not 0 <= usage.get("prompt_cache_hit_tokens", 0) <= counts[0]
                or not isinstance(choice["message"].get("content") or "", str)
                or not isinstance(choice["finish_reason"], str)):
            raise ValueError
    except (AttributeError, TypeError, ValueError, IndexError, KeyError) as err:
        raise InvalidReply("Invalid response structure") from err



def deepseek(payload, timeout, send_json):
    if os.environ.get("BUGBOT_DEEPSEEK_TRANSPORT") == "openmo-stream":
        from openmo_stream import send
        return send(payload, timeout)
    req = urllib.request.Request("https://api.deepseek.com/chat/completions",
        json.dumps(payload).encode(), headers={"Content-Type": "application/json",
        "Authorization": "Bearer " + os.environ["DEEPSEEK_API_KEY"]})
    return send_json(req, timeout)
