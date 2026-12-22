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

    def complete(self, prompt: str) -> ModelResponse:
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("Prompt must be a non-empty string.")
        return self._provider.complete(prompt)


def create_gateway(settings: Settings) -> ModelGateway:
    if settings.provider == "nvidia":
        from bugbot.models.providers.nvidia import NvidiaProvider
        return ModelGateway(NvidiaProvider(settings))

    raise ValueError(f"Unsupported provider: {settings.provider}")
