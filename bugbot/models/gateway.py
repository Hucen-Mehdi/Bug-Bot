"""Provider-independent interface for language models."""

from dataclasses import dataclass
from typing import Protocol

import time

from bugbot.core.config import Settings
from bugbot.core.errors import ModelError
from bugbot.models.budget import Budget


@dataclass(frozen=True, slots=True)
class ModelResponse:
    content: str
    model: str
    prompt_tokens: int | None
    completion_tokens: int | None
    total_tokens: int | None
    finish_reason: str | None


class ModelProvider(Protocol):
    def complete(self, prompt: str) -> ModelResponse:
        """Generate a response from a prompt."""


RETRYABLE = ("timed out", "empty content", "truncated", "request failed", "HTTP 429", "HTTP 5")


class ModelGateway:
    def __init__(self, provider: ModelProvider, retries: int = 2, backoff_s: float = 1.0, budget: Budget | None = None):
        self._provider = provider
        self.retries = retries
        self.backoff_s = backoff_s
        self.call_log = []
        self.budget = budget
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.total_tokens = 0
        self.requests = 0
        self.usage_incomplete = False

    def reset_usage(self):
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.total_tokens = 0
        self.requests = 0
        self.usage_incomplete = False
        self.call_log = []

    def complete(self, prompt: str, *, timeout_s=None) -> ModelResponse:
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("Prompt must be a non-empty string.")

        # Tool calls reserve one token per UTF-8 byte plus framing overhead.
        # Budget.reserve uses a 4 chars/token estimate on the legacy path.
        size = len(prompt) if timeout_s is None else 4 * (len(prompt.encode("utf8")) + 256)
        reserved = self.budget.reserve(size) if self.budget else 0.0
        attempt = 0
        while True:
            attempt += 1
            started = time.monotonic()
            try:
                if timeout_s is not None and hasattr(self._provider, "complete_with_timeout"):
                    response = self._provider.complete_with_timeout(prompt, timeout_s)
                elif timeout_s is not None:
                    response = self._provider.complete(prompt)
                else:
                    try:
                        response = self._provider.complete(prompt, attempt=attempt)
                    except TypeError:
                        response = self._provider.complete(prompt)
            except ModelError as exc:
                self.requests += 1
                self.usage_incomplete = True
                self.call_log.append({"attempt": attempt, "ok": False,
                    "error": str(exc), "duration_s": round(time.monotonic() - started, 3),
                    "prompt_chars": len(prompt), "content": None,
                    "finish_reason": None, "total_tokens": None})
                if self.budget:
                    self.budget.charge(reserved)
                if attempt > self.retries or not any(k in str(exc) for k in RETRYABLE):
                    raise
                reserved = self.budget.reserve(len(prompt)) if self.budget else 0.0
                time.sleep(self.backoff_s * (2 ** (attempt - 1)))
                continue
            break
        self.requests += 1
        if self.budget:
            self.budget.charge(reserved, response.prompt_tokens, response.completion_tokens)
        self.call_log.append({"attempt": attempt, "ok": True, "error": None,
            "duration_s": round(time.monotonic() - started, 3),
            "prompt_chars": len(prompt), "content": response.content,
            "finish_reason": response.finish_reason,
            "total_tokens": response.total_tokens})

        if (
            response.prompt_tokens is None
            or response.completion_tokens is None
        ):
            self.usage_incomplete = True
        else:
            self.prompt_tokens += response.prompt_tokens
            self.completion_tokens += response.completion_tokens

        if response.total_tokens is not None:
            self.total_tokens += response.total_tokens
        elif (
            response.prompt_tokens is not None
            and response.completion_tokens is not None
        ):
            self.total_tokens += (
                response.prompt_tokens + response.completion_tokens
            )
        else:
            self.usage_incomplete = True

        return response


def create_gateway(settings: Settings) -> ModelGateway:
    if settings.provider == "local":
        from bugbot.models.providers.local import LocalProvider
        settings.validate()
        return ModelGateway(LocalProvider(settings), retries=0,
                            budget=Budget(settings.max_cost_usd, settings.model, settings.model_max_tokens))
    if settings.provider == "fake":
        from bugbot.models.providers.fake import FakeProvider
        return ModelGateway(FakeProvider(settings), retries=settings.model_retries, budget=Budget(settings.max_cost_usd, "fake", settings.model_max_tokens))
    if settings.provider == "gemini":
        from bugbot.models.providers.gemini import GeminiProvider
        return ModelGateway(GeminiProvider(settings), retries=settings.model_retries, budget=Budget(settings.max_cost_usd, settings.model, settings.model_max_tokens))
    if settings.provider == "nvidia":
        from bugbot.models.providers.nvidia import NvidiaProvider
        return ModelGateway(NvidiaProvider(settings), retries=settings.model_retries, budget=Budget(settings.max_cost_usd, settings.model, settings.model_max_tokens))

    raise ValueError(f"Unsupported provider: {settings.provider}")
