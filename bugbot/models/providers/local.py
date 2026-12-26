"""Local llama.cpp chat adapter with no credentials or cloud dispatch."""

import logging

import requests

from bugbot.core.errors import ModelError
from bugbot.models.gateway import ModelResponse


def _object(**fields):
    return {"type": "object", "properties": fields, "required": list(fields),
            "additionalProperties": False}


_STRING = {"type": "string", "minLength": 1}
_LINE = {"type": "integer", "minimum": 1}
_RANGE = dict(path=_STRING, start=_LINE, end=_LINE)
_TOOL_SCHEMA = {
    "oneOf": [
        _object(tool={"const": "edit"}, reason=_STRING,
                edits={"type": "array", "minItems": 1, "maxItems": 12,
                       "items": _object(**_RANGE, text={"type": "string"})},
                test={"type": "boolean"}),
        _object(tool={"const": "read"}, **_RANGE),
        _object(tool={"const": "search"}, query=_STRING),
        _object(tool={"const": "test"}),
    ]
}


def _repair_options(prompt):
    # Only constrain controller requests. Keep smoke tests and other prompts plain.
    from bugbot.agents.repair_tools import REPAIR_ONLY, RULES
    if prompt.startswith(REPAIR_ONLY):
        return prompt, {
            "cache_prompt": True,
            "response_format": {"type": "json_schema",
                                "json_schema": {"name": "repair_edit", "schema": _TOOL_SCHEMA["oneOf"][0]}},
        }
    if not prompt.startswith(RULES + "Calls left including this one: "):
        return prompt, {}
    # Leave the stable evidence prefix in llama.cpp's KV cache across turns.
    counter, _, evidence = prompt[len(RULES):].partition("\n")
    return RULES + evidence + "\n" + counter, {
        "cache_prompt": True,
        "response_format": {"type": "json_schema",
                            "json_schema": {"name": "repair_action", "schema": _TOOL_SCHEMA}},
    }


class LocalProvider:
    def __init__(self, settings):
        self.settings = settings
        self.session = requests.Session()
        self.session.trust_env = False

    def complete(self, prompt):
        return self.complete_with_timeout(prompt, self.settings.request_timeout_s)

    def complete_with_timeout(self, prompt, seconds):
        cfg = self.settings
        prompt, options = _repair_options(prompt)
        try:
            response = self.session.post(
                cfg.base_url + "/chat/completions",
                json={
                    **options,
                    "model": cfg.model,
                    "messages": [{"role": "user", "content": prompt}],
                    "temperature": 0,
                    "max_tokens": cfg.model_max_tokens,
                    "chat_template_kwargs": {"enable_thinking": cfg.local_thinking},
                },
                timeout=min(seconds, cfg.request_timeout_s),
                allow_redirects=False,
            )
            if response.status_code != 200:
                raise ModelError(f"Local server returned HTTP {response.status_code}.")
            data = response.json()
            choice = data["choices"][0]
            if cfg.local_thinking:
                reasoning = choice["message"].get("reasoning_content")
                logging.getLogger(__name__).info(
                    "Local response reasoning characters: %d", len(reasoning or "")
                )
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
