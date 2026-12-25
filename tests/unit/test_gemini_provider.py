import os, unittest
from unittest.mock import patch
from bugbot.core.config import Settings
from bugbot.core.errors import ModelError
from bugbot.models.gateway import ModelResponse, create_gateway
from bugbot.models.providers.gemini import GeminiProvider
from bugbot.models.providers.nvidia import NvidiaProvider

def settings(**kw):
    base = dict(provider="gemini", model="gemini-helium", api_key="test-key",
                base_url="https://generativelanguage.googleapis.com/v1beta/openai",
                max_attempts=3, max_cost_usd=2.0, request_timeout_s=60,
                workspace_root="/tmp", log_level="INFO")
    base.update(kw); return Settings(**base)

class GeminiTests(unittest.TestCase):
    def test_gateway_creates_gemini(self):
        gw = create_gateway(settings())
        self.assertIsInstance(gw._provider, GeminiProvider)
    def test_fallback_to_nvidia_on_failure(self):
        resp = ModelResponse("ok", "nemotron", 1, 1, 2, "stop")
        with patch.object(GeminiProvider, "_native_complete", side_effect=ModelError("quota")), patch.object(NvidiaProvider, "complete", return_value=resp) as m, \
             patch.dict(os.environ, {"NVIDIA_API_KEY": "k", "NVIDIA_MODEL": "nvidia/nemotron-3.5-lightning-30b-a3b"}):
            out = GeminiProvider(settings()).complete("hi")
        self.assertEqual(out.content, "ok"); self.assertEqual(m.call_count, 1)
    def test_no_fallback_without_nvidia_env(self):
        with patch.object(GeminiProvider, "_native_complete", side_effect=ModelError("quota")), \
             patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(ModelError):
                GeminiProvider(settings()).complete("hi")
if __name__ == "__main__":
    unittest.main()
