"""NVIDIA OpenAI-compatible chat completion adapter."""

import json
import time

import requests

from bugbot.core.config import Settings
from bugbot.core.errors import ModelError
from bugbot.models.gateway import ModelResponse


class NvidiaProvider:
    def __init__(self, settings: Settings):
        self._settings = settings
        self._model = settings.model
        self._api_key = settings.api_key
        self._endpoint = f"{settings.base_url}/chat/completions"
        self._timeout = settings.request_timeout_s
        self._max_tokens = settings.model_max_tokens
        self._session = requests.Session()

    def complete_with_timeout(self, prompt, seconds):
        previous = self._timeout
        try:
            self._timeout = min(seconds, previous)
            return self.complete(prompt)
        finally:
            self._timeout = previous

    def complete(self, prompt: str, attempt: int = 1) -> ModelResponse:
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
            response.raise_for_status()
            # requests timeout is per-read: a slow-drip stream never
            # trips it (bench run 12 ran 10m44s at a 60s timeout).
            # Enforce a total deadline for the whole call instead.
            data = self._read_stream(response, deadline_s=self._timeout)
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
            raise ModelError(f"Model provider returned empty content (finish_reason={finish_reason}).")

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
            finish_reason=finish_reason,
        )


    def _payload(self, prompt, attempt):
        payload = {
            "model": self._model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0 if self._settings.tool_repair else 0.2,
            # On retry after empty/length, change parameters: more room.
            "max_tokens": self._max_tokens * (2 if attempt > 1 else 1),
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if any(k in self._model.lower() for k in ("nemotron", "glm", "kimi")):
            payload["chat_template_kwargs"] = {"enable_thinking": False}
        return payload

    @staticmethod
    def _read_stream(response, deadline_s=None):
        """Assemble an SSE stream into the non-streaming response shape."""
        content_parts = []
        finish_reason = None
        usage = {}
        model = None
        saw_chunk = False
        started = time.monotonic()
        for line in response.iter_lines(decode_unicode=True):
            if deadline_s is not None and time.monotonic() - started > deadline_s:
                response.close()
                raise requests.Timeout(
                    f"Model stream exceeded total deadline of {deadline_s}s.")
            if not line or not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                break
            try:
                chunk = json.loads(payload)
            except ValueError:
                continue
            saw_chunk = True
            model = chunk.get("model") or model
            if isinstance(chunk.get("usage"), dict):
                usage = chunk["usage"]
            for choice in chunk.get("choices") or []:
                delta = choice.get("delta") or {}
                piece = delta.get("content") or delta.get("reasoning_content") if False else delta.get("content")
                if isinstance(piece, str):
                    content_parts.append(piece)
                if choice.get("finish_reason"):
                    finish_reason = choice["finish_reason"]
        if not saw_chunk:
            # Provider ignored streaming; fall back to plain JSON body.
            return response.json()
        return {
            "model": model,
            "choices": [{
                "message": {"content": "".join(content_parts)},
                "finish_reason": finish_reason,
            }],
            "usage": usage,
        }
