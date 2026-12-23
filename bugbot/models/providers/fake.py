"""Scripted fake provider for tests: canned responses, no API call.

Special responses: __TIMEOUT__, __EMPTY__, __TRUNCATED__ raise the
matching ModelError so gateway retry/logging can be tested.
"""

from pathlib import Path

from bugbot.core.errors import ModelError
from bugbot.models.gateway import ModelResponse


class FakeProvider:
    def __init__(self, settings):
        self.settings = settings
        self.i = 0

    def complete(self, prompt):
        sep = "\n---BUGBOT---\n"
        parts = (
            Path(self.settings.fake_response_file).read_text().split(sep)
            if self.settings.fake_response_file else [""]
        )
        text = parts[min(self.i, len(parts) - 1)]
        self.i += 1
        marker = text.strip()
        if marker == "__TIMEOUT__":
            raise ModelError("Model request timed out.")
        if marker == "__EMPTY__":
            raise ModelError("Model provider returned empty content.")
        if marker == "__TRUNCATED__":
            raise ModelError("Model output was truncated by the token limit.")
        return ModelResponse(
            content=text,
            prompt_tokens=len(prompt) // 4,
            completion_tokens=len(text) // 4,
            total_tokens=(len(prompt) + len(text)) // 4,
            model="fake",
            finish_reason="stop",
        )
