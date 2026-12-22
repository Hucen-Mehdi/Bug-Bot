import unittest
from unittest.mock import patch

from bugbot.core.config import Settings
from bugbot.core.errors import ConfigurationError


class SettingsTests(unittest.TestCase):
    def valid_env(self):
        return {
            "BUGBOT_MODEL_PROVIDER": "nvidia",
            "NVIDIA_MODEL": "test-model",
            "NVIDIA_API_KEY": "test-key",
        }

    def test_loads_valid_configuration(self):
        with patch.dict("os.environ", self.valid_env(), clear=True):
            settings = Settings.from_env()
        self.assertEqual(settings.provider, "nvidia")
        self.assertEqual(settings.max_attempts, 3)
        self.assertEqual(settings.max_cost_usd, 2.0)

    def test_rejects_missing_api_key(self):
        env = self.valid_env()
        env.pop("NVIDIA_API_KEY")
        with patch.dict("os.environ", env, clear=True):
            with self.assertRaises(ConfigurationError):
                Settings.from_env()

    def test_rejects_missing_model(self):
        env = self.valid_env()
        env.pop("NVIDIA_MODEL")
        with patch.dict("os.environ", env, clear=True):
            with self.assertRaises(ConfigurationError):
                Settings.from_env()

    def test_rejects_invalid_attempt_limit(self):
        env = self.valid_env()
        env["BUGBOT_MAX_ATTEMPTS"] = "0"
        with patch.dict("os.environ", env, clear=True):
            with self.assertRaises(ConfigurationError):
                Settings.from_env()

    def test_rejects_non_https_endpoint(self):
        env = self.valid_env()
        env["NVIDIA_BASE_URL"] = "http://example.com"
        with patch.dict("os.environ", env, clear=True):
            with self.assertRaises(ConfigurationError):
                Settings.from_env()


if __name__ == "__main__":
    unittest.main()
