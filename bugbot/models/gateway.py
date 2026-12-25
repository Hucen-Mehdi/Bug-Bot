"""Provider-independent interface for language models."""

import inspect
import time
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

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


@runtime_checkable
class _VariableOutputProvider(Protocol):
    def output_cap(self, attempt: int) -> int: ...


RETRYABLE = ("timed out", "empty content", "truncated", "request failed", "HTTP 429", "HTTP 5")


class ModelGateway:
    def __init__(self, provider: ModelProvider, retries: int = 2, backoff_s: float = 1.0, budget: Budget | None = None):
        self._provider = provider
        try:
            inspect.signature(provider.complete).bind("prompt", attempt=1)
        except (TypeError, ValueError):
            self._accepts_attempt = False
        else:
            self._accepts_attempt = True
        self.retries = retries
        self.backoff_s = backoff_s
        self.call_log = []
        self.budget = budget
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.run_deadline: float | None = None
        self.total_tokens = 0
        self.requests = 0
        self.usage_incomplete = False

    def reset_usage(self):
        if self.budget:
            self.budget.spent_usd = 0.0
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.total_tokens = 0
        self.requests = 0
        self.usage_incomplete = False
        self.call_log = []

    def complete(self, prompt: str) -> ModelResponse:
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("Prompt must be a non-empty string.")

        timeout = getattr(self._provider, "request_timeout_s", None)
        provider_has_deadline = isinstance(timeout, (int, float))
        deadline = time.monotonic() + timeout if provider_has_deadline else None
        if self.run_deadline is not None:
            deadline = min(self.run_deadline, deadline) if deadline is not None else self.run_deadline
        attempt = 0
        while True:
            remaining = deadline - time.monotonic() if deadline is not None else None
            if remaining is not None and remaining <= 0:
                raise ModelError("Model request timed out before retry.")
            attempt += 1
            reserved = 0.0
            if self.budget:
                output_cap = self.budget.max_output_tokens
                if isinstance(self._provider, _VariableOutputProvider):
                    output_cap = self._provider.output_cap(attempt)
                reserved = self.budget.reserve(len(prompt.encode("utf-8")), output_cap)
            started = time.monotonic()
            try:
                if provider_has_deadline:
                    response = self._provider.complete(prompt, attempt=attempt, timeout_s=remaining)
                elif self._accepts_attempt:
                    response = self._provider.complete(prompt, attempt=attempt)
                else:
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
                delay = self.backoff_s * (2 ** (attempt - 1))
                if deadline is not None and time.monotonic() + delay >= deadline:
                    raise
                time.sleep(delay)
                continue
            break
        self.requests += 1
        if self.budget:
            self.budget.charge(reserved, response.prompt_tokens, response.completion_tokens)
        self.call_log.append({"attempt": attempt, "ok": True, "error": None,
            "duration_s": round(time.monotonic() - started, 3),
            "prompt_chars": len(prompt), "response_chars": len(response.content),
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
    if settings.provider == "fake":
        from bugbot.models.providers.fake import FakeProvider
        return ModelGateway(FakeProvider(settings), retries=settings.model_retries, budget=Budget(settings.max_cost_usd, "fake", settings.model_max_tokens))
    if settings.provider == "nvidia":
        from bugbot.models.providers.nvidia import NvidiaProvider
        return ModelGateway(NvidiaProvider(settings), retries=settings.model_retries, budget=Budget(settings.max_cost_usd, settings.model, settings.model_max_tokens))

    raise ValueError(f"Unsupported provider: {settings.provider}")
