from dataclasses import replace
from unittest.mock import Mock

import pytest

from bugbot.core.config import Settings
from bugbot.core.errors import ConfigurationError, ModelError
from bugbot.core.repo_repair import _backup, _settings
from bugbot.models.gateway import create_gateway


@pytest.fixture
def local(monkeypatch, tmp_path):
    monkeypatch.setenv("BUGBOT_MODEL_PROVIDER", "local")
    monkeypatch.setenv("BUGBOT_NEMOTRON_FALLBACK", "1")
    monkeypatch.setenv("NVIDIA_API_KEY", "unused")
    monkeypatch.setenv("NVIDIA_BASE_URL", "https://example.org")
    return _settings(Settings.from_env(tmp_path / "missing.env"))


def test_no_cloud(local):
    assert not local.api_key and not local.nemotron_fallback
    assert _backup(local) is None
    with pytest.raises(ConfigurationError):
        create_gateway(replace(local, base_url="https://example.org"))


def test_local_completion(local):
    gateway = create_gateway(local)
    session = gateway._provider.session
    assert not session.trust_env
    session.post = Mock()
    response = session.post.return_value
    response.status_code = 200
    response.json.return_value = {
        "choices": [{"message": {"content": "abc"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 6, "completion_tokens": 2, "total_tokens": 8},
    }
    assert gateway.complete("hello", timeout_s=5).content == "abc"
    args, kwargs = session.post.call_args
    assert args == ("http://127.0.0.1:18081/v1/chat/completions",)
    assert not kwargs["allow_redirects"] and kwargs["timeout"] == 5
    assert gateway.total_tokens == 8 and gateway.budget.spent_usd == 0


@pytest.mark.parametrize("status,choices", [(302, []), (200, []), (200, [
    {"message": {"content": "partial"}, "finish_reason": "length"}
])])
def test_local_failure_no_retry(local, status, choices):
    gateway = create_gateway(local)
    post = gateway._provider.session.post = Mock()
    post.return_value.status_code = status
    post.return_value.json.return_value = {"choices": choices}
    with pytest.raises(ModelError):
        gateway.complete("hello")
    post.assert_called_once()

def test_local_repair_schema_and_cache(local):
    from bugbot.agents.repair_tools import RULES
    from bugbot.core.untrusted import wrap_untrusted
    from bugbot.models.providers.local import _repair_options

    evidence = wrap_untrusted("evidence", "example")
    payloads = []
    for left in (3, 2):
        prompt = RULES + f"Calls left including this one: {left}\n" + evidence
        body, options = _repair_options(prompt)
        assert body.startswith(RULES + evidence)
        assert body.endswith(str(left))
        assert options["cache_prompt"]
        payloads.append(options)
    assert payloads[0] == payloads[1]
    schema = options["response_format"]["json_schema"]["schema"]
    tools = {s["properties"]["tool"]["const"]: s for s in schema["oneOf"]}
    assert set(tools) == {"read", "search", "edit", "test"}
    assert "reason" in tools["edit"]["required"]
    assert tools["edit"]["properties"]["reason"]["minLength"] == 1
    assert _repair_options("hello") == ("hello", {})


def test_local_thinking_opt_in(local, monkeypatch, tmp_path):
    assert not local.local_thinking
    monkeypatch.setenv("BUGBOT_LOCAL_THINKING", "1")
    monkeypatch.setenv("BUGBOT_REQUEST_TIMEOUT", "465")
    cfg = _settings(Settings.from_env(tmp_path / "no.env"))
    gateway = create_gateway(cfg)
    post = gateway._provider.session.post = Mock()
    post.return_value.status_code = 200
    post.return_value.json.return_value = {
        "choices": [{"message": {"content": "answer", "reasoning_content": "private"},
                     "finish_reason": "stop"}]
    }
    assert gateway.complete("hello").content == "answer"
    assert post.call_args.kwargs["json"]["chat_template_kwargs"]["enable_thinking"]
    assert post.call_args.kwargs["timeout"] == 465
