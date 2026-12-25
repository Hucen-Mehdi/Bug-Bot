import importlib.util
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from bugbot.core.config import Settings
from bugbot.core.errors import ConfigurationError


HOME_ENV = {key: os.environ[key] for key in ("HOME", "USERPROFILE") if key in os.environ}


class SettingsTests(unittest.TestCase):
    def valid_env(self):
        return {
            "BUGBOT_MODEL_PROVIDER": "nvidia",
            "NVIDIA_MODEL": "test-model",
            "NVIDIA_API_KEY": "test-key",
        }

    def test_loads_valid_configuration(self):
        with patch.dict("os.environ", HOME_ENV | self.valid_env(), clear=True):
            settings = Settings.from_env(env_file="/nonexistent/bugbot-test.env")
        self.assertEqual(settings.provider, "nvidia")
        self.assertEqual(settings.max_attempts, 3)
        self.assertEqual(settings.max_cost_usd, 2.0)

    def test_rejects_missing_api_key(self):
        env = self.valid_env()
        env.pop("NVIDIA_API_KEY")
        with patch.dict("os.environ", HOME_ENV | env, clear=True):
            with self.assertRaises(ConfigurationError):
                Settings.from_env(env_file="/nonexistent/bugbot-test.env")

    def test_rejects_missing_model(self):
        env = self.valid_env()
        env.pop("NVIDIA_MODEL")
        with patch.dict("os.environ", HOME_ENV | env, clear=True):
            with self.assertRaises(ConfigurationError):
                Settings.from_env(env_file="/nonexistent/bugbot-test.env")

    def test_rejects_invalid_attempt_limit(self):
        env = self.valid_env()
        env["BUGBOT_MAX_ATTEMPTS"] = "0"
        with patch.dict("os.environ", HOME_ENV | env, clear=True):
            with self.assertRaises(ConfigurationError):
                Settings.from_env(env_file="/nonexistent/bugbot-test.env")

    def test_rejects_non_https_endpoint(self):
        env = self.valid_env()
        env["NVIDIA_BASE_URL"] = "http://example.com"
        with patch.dict("os.environ", HOME_ENV | env, clear=True):
            with self.assertRaises(ConfigurationError):
                Settings.from_env(env_file="/nonexistent/bugbot-test.env")



class DotenvLoadingTests(unittest.TestCase):
    @unittest.skipUnless(importlib.util.find_spec("dotenv"), "python-dotenv not installed in this environment")
    def test_loads_dotenv_file(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text("NVIDIA_API_KEY=fake-test-key\nNVIDIA_MODEL=fake/model\n")
            with patch.dict("os.environ", HOME_ENV | {}, clear=True):
                settings = Settings.from_env(env_file=env_file)
            self.assertTrue(settings.api_key)
            self.assertEqual(settings.model, "fake/model")

    def test_real_environment_takes_precedence_over_dotenv(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text("NVIDIA_API_KEY=fake-test-key\nNVIDIA_MODEL=dotenv/model\n")
            env = {"NVIDIA_API_KEY": "fake-env-key", "NVIDIA_MODEL": "env/model"}
            with patch.dict("os.environ", HOME_ENV | env, clear=True):
                settings = Settings.from_env(env_file=env_file)
            self.assertEqual(settings.model, "env/model")

    def test_missing_dotenv_file_is_not_an_error(self):
        env = {"NVIDIA_API_KEY": "fake-env-key", "NVIDIA_MODEL": "env/model"}
        with patch.dict("os.environ", HOME_ENV | env, clear=True):
            settings = Settings.from_env(env_file="/nonexistent/bugbot-test.env")
        self.assertEqual(settings.model, "env/model")


if __name__ == "__main__":
    unittest.main()
