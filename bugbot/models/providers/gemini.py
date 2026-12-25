"""Google Gemini provider (native generateContent endpoint), NVIDIA fallback.

Verified 2026-12-26 in Codespace: gemini-helium native endpoint HTTP 200,
29.6s, 40 tokens. The OpenAI-compatible endpoint timed out / 503 for
helium, hydrogen and 3.8-flash, so native is the route.

Gemini primary: GEMINI_API_KEY (or GOOGLE_API_KEY), GEMINI_MODEL
(default gemini-helium, free tier). If a Gemini call fails and
NVIDIA_API_KEY + NVIDIA_MODEL are set, the same prompt is retried once
on NVIDIA so a Gemini outage/quota error does not kill the bug.
Keys are read from the environment only and never logged.
"""

import os
from dataclasses import replace

from bugbot.core.config import Settings
from bugbot.core.errors import ModelError
from bugbot.models.gateway import ModelResponse
from bugbot.models.providers.nvidia import NvidiaProvider


class GeminiProvider(NvidiaProvider):
    """Gemini via its OpenAI-compatible chat completions endpoint."""

    def complete(self, prompt: str, attempt: int = 1) -> ModelResponse:
        try:
            return self._native_complete(prompt, attempt)
        except ModelError:
            if self._settings.tool_repair:
                raise
            fallback = self._nvidia_fallback()
            if fallback is None:
                raise
            return fallback.complete(prompt, attempt)

    def _native_complete(self, prompt, attempt):
        import requests, time
        url = (f"https://generativelanguage.googleapis.com/v1beta/models/"
               f"{self._model}:generateContent")
        level = os.getenv("GEMINI_THINKING_LEVEL", "").strip().upper()
        thinking = ({"thinkingLevel": level} if level else
                    {"thinkingBudget": int(os.getenv("GEMINI_THINKING_BUDGET", "0"))})
        try:
            r = self._session.post(
                url, headers={"x-goog-api-key": self._api_key,
                              "Content-Type": "application/json"},
                json={"contents": [{"parts": [{"text": prompt}]}],
                      "generationConfig": {
                          "temperature": 0.2,
                          "maxOutputTokens": self._max_tokens * (2 if attempt > 1 else 1),
                          "thinkingConfig": thinking}},
                timeout=self._timeout)
            r.raise_for_status()
            data = r.json()
        except requests.Timeout as exc:
            raise ModelError("Model request timed out.") from exc
        except requests.HTTPError as exc:
            status = exc.response.status_code if exc.response is not None else "unknown"
            raise ModelError(f"Model provider returned HTTP {status}.") from exc
        except (requests.RequestException, ValueError) as exc:
            raise ModelError("Model provider request failed.") from exc
        try:
            cand = data["candidates"][0]
            parts = cand["content"]["parts"]
            content = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
        except (KeyError, IndexError, TypeError) as exc:
            raise ModelError("Model provider response has an invalid structure.") from exc
        finish = cand.get("finishReason")
        if finish == "MAX_TOKENS":
            raise ModelError("Model output was truncated by the token limit.")
        if not content.strip():
            raise ModelError(f"Model provider returned empty content (finish_reason={finish}).")
        usage = data.get("usageMetadata") or {}
        output = usage.get("candidatesTokenCount")
        if output is not None:
            output += usage.get("thoughtsTokenCount") or 0
        return ModelResponse(content=content, model=self._model,
            prompt_tokens=usage.get("promptTokenCount"),
            completion_tokens=output,
            total_tokens=usage.get("totalTokenCount"), finish_reason=finish)

    def _nvidia_fallback(self):
        key = os.getenv("NVIDIA_API_KEY", "").strip()
        model = os.getenv("NVIDIA_MODEL", "").strip()
        if not key or not model:
            return None
        settings = replace(
            self._settings, provider="nvidia", model=model, api_key=key,
            base_url=os.getenv(
                "NVIDIA_BASE_URL", "https://integrate.api.nvidia.com/v1"
            ).rstrip("/"),
        )
        return NvidiaProvider(settings)
