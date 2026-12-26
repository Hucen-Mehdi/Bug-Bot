"""Local llama.cpp chat adapter with no credentials or cloud dispatch."""

import requests

from bugbot.core.errors import ModelError
from bugbot.models.gateway import ModelResponse


class LocalProvider:
    def __init__(self, settings):
        self.settings = settings
        self.session = requests.Session()
        self.session.trust_env = False

    def complete(self, prompt):
        return self.complete_with_timeout(prompt, self.settings.request_timeout_s)

    def complete_with_timeout(self, prompt, seconds):
        cfg = self.settings
        try:
            response = self.session.post(
                cfg.base_url + "/chat/completions",
                json={
                    "model": cfg.model,
                    "messages": [{"role": "user", "content": prompt}],
                    "temperature": 0,
                    "max_tokens": cfg.model_max_tokens,
                    "chat_template_kwargs": {"enable_thinking": False},
                },
                timeout=min(seconds, cfg.request_timeout_s),
                allow_redirects=False,
            )
            if response.status_code != 200:
                raise ModelError(f"Local server returned HTTP {response.status_code}.")
            data = response.json()
            choice = data["choices"][0]
            content = choice["message"]["content"]
            if not isinstance(content, str) or not content.strip():
                raise ModelError("Local model returned empty content.")
            if choice.get("finish_reason") == "length":
                raise ModelError("Local model response truncated.")
            usage = data.get("usage") or {}
            return ModelResponse(content.strip(), cfg.model, usage.get("prompt_tokens"),
                                 usage.get("completion_tokens"), usage.get("total_tokens"),
                                 choice.get("finish_reason"))
        except requests.Timeout as exc:
            raise ModelError("Local model request timed out.") from exc
        except requests.RequestException as exc:
            raise ModelError("Local server request failed.") from exc
        except (ValueError, KeyError, TypeError, IndexError, AttributeError) as exc:
            raise ModelError("Invalid local model response.") from exc
