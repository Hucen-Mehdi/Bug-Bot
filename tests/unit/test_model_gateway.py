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
            headers={"Content-Type": "application/json"},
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
        result = NvidiaProvider(settings())._complete("Test", 1)
        self.assertEqual(result.content, "Hello")
        self.assertEqual(result.total_tokens, 15)
        self.assertEqual(result.finish_reason, "stop")

    @patch("bugbot.models.providers.nvidia.requests.Session.post")
    def test_rejects_empty_content(self, post):
        post.return_value = Mock(headers={"Content-Type": "application/json"}, json=lambda: {
            "choices": [{"message": {"content": ""}}]
        })
        with self.assertRaises(ModelError):
            NvidiaProvider(settings())._complete("Test", 1)

    @patch("bugbot.models.providers.nvidia.requests.Session.post")
    def test_handles_timeout(self, post):
        post.side_effect = requests.Timeout()
        with self.assertRaises(ModelError):
            NvidiaProvider(settings())._complete("Test", 1)

    @patch("bugbot.models.providers.nvidia.requests.Session.post")
    def test_handles_http_error_without_leaking_secrets(self, post):
        response = Mock()
        response.status_code = 401
        post.side_effect = requests.HTTPError(response=response)
        with self.assertRaises(ModelError) as caught:
            NvidiaProvider(settings())._complete("Test", 1)
        self.assertNotIn("test-secret", str(caught.exception))

    @patch("bugbot.models.providers.nvidia.requests.Session.post")
    def test_rejects_invalid_response_structure(self, post):
        post.return_value = Mock(headers={"Content-Type": "application/json"}, json=lambda: {"choices": []})
        with self.assertRaises(ModelError):
            NvidiaProvider(settings())._complete("Test", 1)


    def test_gateway_tracks_token_usage(self):
        provider = Mock()
        provider.complete.return_value = ModelResponse(
            "Hello", "test-model", 10, 5, 15, "stop"
        )
        gateway = ModelGateway(provider)

        gateway.complete("First")
        gateway.complete("Second")

        self.assertEqual(gateway.requests, 2)
        self.assertEqual(gateway.prompt_tokens, 20)
        self.assertEqual(gateway.completion_tokens, 10)
        self.assertEqual(gateway.total_tokens, 30)

    def test_gateway_resets_usage(self):
        provider = Mock()
        provider.complete.return_value = ModelResponse(
            "Hello", "test-model", 10, 5, 15, "stop"
        )
        gateway = ModelGateway(provider)
        gateway.complete("Test")
        gateway.reset_usage()

        self.assertEqual(gateway.requests, 0)
        self.assertEqual(gateway.prompt_tokens, 0)
        self.assertEqual(gateway.completion_tokens, 0)
        self.assertEqual(gateway.total_tokens, 0)
        self.assertFalse(gateway.usage_incomplete)

    @patch("bugbot.models.providers.nvidia.requests.Session.post")
    def test_rejects_non_object_json(self, post):
        post.return_value = Mock(headers={"Content-Type": "application/json"}, json=lambda: ["invalid"])
        with self.assertRaises(ModelError):
            NvidiaProvider(settings())._complete("Test", 1)

    @patch("bugbot.models.providers.nvidia.requests.Session.post")
    def test_rejects_truncated_output(self, post):
        post.return_value = Mock(headers={"Content-Type": "application/json"}, json=lambda: {
            "choices": [{
                "message": {"content": "partial output"},
                "finish_reason": "length",
            }]
        })
        with self.assertRaises(ModelError):
            NvidiaProvider(settings())._complete("Test", 1)


if __name__ == "__main__":
    unittest.main()


class RetryAndLogTests(unittest.TestCase):
    def _gateway(self, parts):
        import tempfile

        from bugbot.models.providers.fake import FakeProvider
        f = tempfile.NamedTemporaryFile("w", delete=False)
        f.write("\n---BUGBOT---\n".join(parts)); f.close()
        s = settings()
        object.__setattr__(s, "fake_response_file", f.name)
        return ModelGateway(FakeProvider(s), retries=2, backoff_s=0)

    def test_empty_then_success_is_logged_and_costed(self):
        g = self._gateway(["__EMPTY__", "ok"])
        self.assertEqual(g.complete("prompt").content, "ok")
        self.assertEqual(g.requests, 2)
        self.assertTrue(g.usage_incomplete)
        self.assertEqual([c["ok"] for c in g.call_log], [False, True])
        self.assertGreater(g.total_tokens, 0)

    def test_timeout_exhausts_retries(self):
        g = self._gateway(["__TIMEOUT__"])
        with self.assertRaises(ModelError):
            g.complete("prompt")
        self.assertEqual(g.requests, 3)
        self.assertEqual(len(g.call_log), 3)

    def test_truncated_is_retried(self):
        g = self._gateway(["__TRUNCATED__", "fine"])
        self.assertEqual(g.complete("prompt").content, "fine")

    @patch("bugbot.models.providers.nvidia.requests.Session.post")
    def test_streaming_response_assembled(self, post):
        lines = [
            'data: {"model":"m","choices":[{"delta":{"content":"Hel"},"finish_reason":null}]}',
            'data: {"choices":[{"delta":{"content":"lo"},"finish_reason":"stop"}],"usage":{"prompt_tokens":3,"completion_tokens":2,"total_tokens":5}}',
            "data: [DONE]",
        ]
        post.return_value = Mock(status_code=200, headers={"Content-Type": "text/event-stream"},
            iter_lines=lambda decode_unicode=True: iter(lines))
        result = NvidiaProvider(settings())._complete("Test", 1)
        self.assertEqual(result.content, "Hello")
        self.assertEqual(result.total_tokens, 5)
        self.assertEqual(result.finish_reason, "stop")


class BudgetTests(unittest.TestCase):
    def test_tiny_budget_stops_before_call(self):
        from bugbot.models.budget import Budget
        provider = Mock()
        g = ModelGateway(provider, budget=Budget(0.000001, "moonshotai/kimi-k3.1-pro", 16000))
        with self.assertRaises(ModelError):
            g.complete("x" * 4000)
        provider.complete.assert_not_called()

    def test_missing_usage_charges_reserve_not_zero(self):
        from bugbot.models.budget import Budget
        b = Budget(2.0, "moonshotai/kimi-k3.1-pro", 16000)
        reserved = b.reserve(4000)
        charged = b.charge(reserved, None, None)
        self.assertEqual(charged, reserved)
        self.assertGreater(b.spent_usd, 0)

    def test_actual_usage_charged(self):
        from bugbot.models.budget import Budget
        b = Budget(2.0, "fake", 16000)
        self.assertEqual(b.charge(1.0, 100, 100), 0.0)


def test_provider_type_error_is_not_retried():
    provider = Mock()
    provider.complete.side_effect = TypeError("provider bug")
    with unittest.TestCase().assertRaisesRegex(TypeError, "provider bug"):
        ModelGateway(provider).complete("prompt")
    provider.complete.assert_called_once()


def test_expanded_retry_does_not_exceed_budget():
    from bugbot.models.budget import Budget, estimate_cost_usd

    config = settings()
    provider = NvidiaProvider(config)
    model = config.model
    first = estimate_cost_usd(model, 6, provider.output_cap(1))
    budget = Budget(first * 2, model, provider.output_cap(1))
    gateway = ModelGateway(provider, budget=budget, backoff_s=0)
    with patch.object(provider, "complete", side_effect=ModelError("Model request timed out.")) as complete:
        with unittest.TestCase().assertRaisesRegex(ModelError, "Budget exceeded"):
            gateway.complete("prompt")
        complete.assert_called_once()
    assert budget.spent_usd == first
    gateway.reset_usage()
    assert budget.spent_usd == 0



def test_slow_drip_respects_gateway_deadline():
    import threading
    import time
    from dataclasses import replace
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    received = threading.Event()
    stop = threading.Event()

    class SlowStream(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            received.set()
            try:
                while not stop.wait(0.03):
                    self.wfile.write(b": keepalive\\n\\n")
                    self.wfile.flush()
            except OSError:
                pass

    with ThreadingHTTPServer(("127.0.0.1", 0), SlowStream) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            config = replace(settings(), base_url=f"http://127.0.0.1:{server.server_port}",
                             request_timeout_s=2)
            gateway = ModelGateway(NvidiaProvider(config), retries=2, backoff_s=0)
            before = time.monotonic()
            with unittest.TestCase().assertRaisesRegex(ModelError, "timed out"):
                gateway.complete("prompt")
            assert time.monotonic() - before < 4
            assert received.is_set()
            assert gateway.requests == 1
        finally:
            stop.set()
            server.shutdown()
            thread.join()
