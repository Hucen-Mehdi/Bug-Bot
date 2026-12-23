"""Provider-independent interface for language models."""

from dataclasses import dataclass
from typing import Protocol

from bugbot.core.config import Settings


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


class ModelGateway:
    def __init__(self, provider: ModelProvider):
        self._provider = provider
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

    def complete(self, prompt: str) -> ModelResponse:
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("Prompt must be a non-empty string.")

        response = self._provider.complete(prompt)
        self.requests += 1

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
        return ModelGateway(FakeProvider(settings))
    if settings.provider == "nvidia":
        from bugbot.models.providers.nvidia import NvidiaProvider
        return ModelGateway(NvidiaProvider(settings))

    raise ValueError(f"Unsupported provider: {settings.provider}")
