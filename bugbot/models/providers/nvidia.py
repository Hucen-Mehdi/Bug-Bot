"""NVIDIA OpenAI-compatible chat completion adapter."""

import json
import subprocess
import sys
from dataclasses import asdict
from types import SimpleNamespace

import requests

from bugbot.core.config import Settings
from bugbot.core.errors import ModelError
from bugbot.models.gateway import ModelResponse


class NvidiaProvider:
    def __init__(self, settings: Settings):
        self._model = settings.model
        self._api_key = settings.api_key
        self._endpoint = f"{settings.base_url}/chat/completions"
        self._timeout = settings.request_timeout_s
        self._max_tokens = settings.model_max_tokens
        self._session = requests.Session()

    @property
    def request_timeout_s(self) -> float:
        return self._timeout

    def complete(self, prompt: str, attempt: int = 1, *,
                 timeout_s: float | None = None) -> ModelResponse:
        # A separate process makes DNS, TLS and blocking socket reads cancellable.
        # The key and prompt travel through stdin only.
        timeout = min(self._timeout, timeout_s) if timeout_s is not None else self._timeout
        if timeout <= 0:
            raise ModelError("Model request timed out before dispatch.")
        config = dict(model=self._model, api_key=self._api_key,
                      base_url=self._endpoint.removesuffix("/chat/completions"),
                      request_timeout_s=timeout, model_max_tokens=self._max_tokens)
        payload = json.dumps(dict(config=config, prompt=prompt, attempt=attempt)).encode()
        try:
            worker = subprocess.run(
                [sys.executable, "-c", "from bugbot.models.providers.nvidia import _worker; _worker()"],
                input=payload, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                check=True, timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise ModelError("Model request timed out.") from exc
        except (subprocess.CalledProcessError, OSError) as exc:
            raise ModelError("Model request worker failed.") from exc
        result = json.loads(worker.stdout)
        if "error" in result:
            raise ModelError(result["error"])
        return ModelResponse(**result)

    def _complete(self, prompt: str, attempt: int) -> ModelResponse:
        try:
            response = self._session.post(
                self._endpoint,
                headers={
                    "Authorization": f"Bearer {self._api_key}",
                    "Content-Type": "application/json",
                },
                json=self._payload(prompt, attempt),
                timeout=self._timeout,
                stream=True,
            )
            try:
                response.raise_for_status()
                if "application/json" in response.headers.get("Content-Type", "").lower():
                    data = response.json()
                else:
                    data = self._read_stream(response)
            finally:
                response.close()
        except requests.Timeout as exc:
            raise ModelError("Model request timed out.") from exc
        except requests.HTTPError as exc:
            status = exc.response.status_code if exc.response is not None else "unknown"
            raise ModelError(f"Model provider returned HTTP {status}.") from exc
        except requests.RequestException as exc:
            raise ModelError("Model provider request failed.") from exc
        except ValueError as exc:
            raise ModelError("Model provider returned invalid JSON.") from exc

        if not isinstance(data, dict):
            raise ModelError("Model provider response must be a JSON object.")

        try:
            choices = data["choices"]
            if not isinstance(choices, list) or not choices:
                raise TypeError("choices must be a non-empty list")
            choice = choices[0]
            if not isinstance(choice, dict):
                raise TypeError("choice must be an object")
            message = choice["message"]
            if not isinstance(message, dict):
                raise TypeError("message must be an object")
            content = message["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ModelError("Model provider response has an invalid structure.") from exc

        finish_reason = choice.get("finish_reason")
        if finish_reason == "length":
            raise ModelError("Model output was truncated by the token limit.")
        if not isinstance(content, str) or not content.strip():
            raise ModelError("Model provider returned empty content.")

        usage = data.get("usage") or {}
        if not isinstance(usage, dict):
            usage = {}

        def token_count(key):
            value = usage.get(key)
            return (
                value
                if isinstance(value, int) and not isinstance(value, bool) and value >= 0
                else None
            )

        return ModelResponse(
            content=content,
            model=data.get("model") if isinstance(data.get("model"), str) else self._model,
            prompt_tokens=token_count("prompt_tokens"),
            completion_tokens=token_count("completion_tokens"),
            total_tokens=token_count("total_tokens"),
            finish_reason=finish_reason if finish_reason in {"stop", "length", "content_filter", "tool_calls"} else None,
        )


    def output_cap(self, attempt: int) -> int:
        return self._max_tokens * (2 if attempt > 1 else 1)

    def _payload(self, prompt, attempt):
        payload = {
            "model": self._model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.2,
            # On retry after empty/length, change parameters: more room.
            "max_tokens": self.output_cap(attempt),
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if any(k in self._model.lower() for k in ("nemotron", "glm", "kimi")):
            payload["chat_template_kwargs"] = {"enable_thinking": False}
        return payload

    @staticmethod
    def _read_stream(response):
        """Assemble an SSE stream into the non-streaming response shape."""
        content_parts = []
        finish_reason = None
        usage = {}
        model = None
        saw_chunk = saw_done = False
        for line in response.iter_lines(decode_unicode=True):
            if not line or not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                saw_done = True
                break
            try:
                chunk = json.loads(payload)
            except ValueError as exc:
                raise ModelError("Model provider returned malformed SSE.") from exc
            if not isinstance(chunk, dict):
                raise ModelError("Model provider returned malformed SSE.")
            saw_chunk = True
            model = chunk.get("model") or model
            if isinstance(chunk.get("usage"), dict):
                usage = chunk["usage"]
            for choice in chunk.get("choices") or []:
                delta = choice.get("delta") or {}
                piece = delta.get("content")
                if isinstance(piece, str):
                    content_parts.append(piece)
                if choice.get("finish_reason"):
                    finish_reason = choice["finish_reason"]
        if not saw_chunk:
            # Provider ignored streaming; fall back to plain JSON body.
            return response.json()
        if not saw_done or not finish_reason:
            raise ModelError("Model output was truncated before the final SSE event.")
        return {
            "model": model,
            "choices": [{
                "message": {"content": "".join(content_parts)},
                "finish_reason": finish_reason,
            }],
            "usage": usage,
        }


def _worker():
    request = json.load(sys.stdin)
    provider = NvidiaProvider(SimpleNamespace(**request["config"]))
    try:
        response = asdict(provider._complete(request["prompt"], request["attempt"]))
    except ModelError as exc:
        response = {"error": str(exc)}
    finally:
        provider._session.close()
    sys.stdout.write(json.dumps(response))
