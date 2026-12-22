import unittest
from unittest.mock import Mock, patch

import requests

from bugbot.core.config import Settings
from bugbot.core.errors import ModelError
from bugbot.models.gateway import ModelGateway, ModelResponse, create_gateway
from bugbot.models.providers.nvidia import NvidiaProvider


def settings():
    return Settings(
        provider="nvidia",
        model="test-model",
        api_key="test-secret",
        base_url="https://example.com/v1",
        max_attempts=3,
        max_cost_usd=2.0,
        request_timeout_s=10,
        workspace_root=Path("/tmp/bugbot-test"),
        log_level="INFO",
    )


from pathlib import Path


class GatewayTests(unittest.TestCase):
    def test_rejects_empty_prompt(self):
        gateway = ModelGateway(Mock())
        with self.assertRaises(ValueError):
            gateway.complete(" ")

    def test_creates_nvidia_provider(self):
        gateway = create_gateway(settings())
        self.assertIsInstance(gateway._provider, NvidiaProvider)

    @patch("bugbot.models.providers.nvidia.requests.Session.post")
    def test_successful_response(self, post):
        post.return_value = Mock(
            status_code=200,
            json=lambda: {
                "model": "test-model",
                "choices": [{
                    "message": {"content": "Hello"},
                    "finish_reason": "stop",
                }],
                "usage": {
                    "prompt_tokens": 10,
                    "completion_tokens": 5,
                    "total_tokens": 15,
                },
            },
        )
        result = NvidiaProvider(settings()).complete("Test")
        self.assertEqual(result.content, "Hello")
        self.assertEqual(result.total_tokens, 15)
        self.assertEqual(result.finish_reason, "stop")

    @patch("bugbot.models.providers.nvidia.requests.Session.post")
    def test_rejects_empty_content(self, post):
        post.return_value = Mock(json=lambda: {
            "choices": [{"message": {"content": ""}}]
        })
        with self.assertRaises(ModelError):
            NvidiaProvider(settings()).complete("Test")

    @patch("bugbot.models.providers.nvidia.requests.Session.post")
    def test_handles_timeout(self, post):
        post.side_effect = requests.Timeout()
        with self.assertRaises(ModelError):
            NvidiaProvider(settings()).complete("Test")

    @patch("bugbot.models.providers.nvidia.requests.Session.post")
    def test_handles_http_error_without_leaking_secrets(self, post):
        response = Mock()
        response.status_code = 401
        post.side_effect = requests.HTTPError(response=response)
        with self.assertRaises(ModelError) as caught:
            NvidiaProvider(settings()).complete("Test")
        self.assertNotIn("test-secret", str(caught.exception))

    @patch("bugbot.models.providers.nvidia.requests.Session.post")
    def test_rejects_invalid_response_structure(self, post):
        post.return_value = Mock(json=lambda: {"choices": []})
        with self.assertRaises(ModelError):
            NvidiaProvider(settings()).complete("Test")


if __name__ == "__main__":
    unittest.main()
