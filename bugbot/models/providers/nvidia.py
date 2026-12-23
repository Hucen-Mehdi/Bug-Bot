"""NVIDIA OpenAI-compatible chat completion adapter."""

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

    def complete(self, prompt: str) -> ModelResponse:
        try:
            response = self._session.post(
                self._endpoint,
                headers={
                    "Authorization": f"Bearer {self._api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": self._model,
                    "messages": [{"role": "user", "content": prompt}],
                    "temperature": 0.2,
                    "max_tokens": self._max_tokens,
                },
                timeout=self._timeout,
            )
            response.raise_for_status()
            data = response.json()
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

        if not isinstance(content, str) or not content.strip():
            raise ModelError("Model provider returned empty content.")

        finish_reason = choice.get("finish_reason")
        if finish_reason == "length":
            raise ModelError("Model output was truncated by the token limit.")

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
