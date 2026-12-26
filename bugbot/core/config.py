"""Centralized, validated Bug-Bot configuration."""

import os
from dataclasses import dataclass, field
from pathlib import Path

try:
    from dotenv import load_dotenv
except ImportError:  # python-dotenv is a declared dependency; degrade gracefully
    def load_dotenv(*args, **kwargs):
        return False

from bugbot.core.errors import ConfigurationError


@dataclass(frozen=True, slots=True)
class Settings:
    provider: str
    model: str
    api_key: str = field(repr=False)
    base_url: str
    max_attempts: int
    max_cost_usd: float
    request_timeout_s: int
    workspace_root: Path
    log_level: str
    model_max_tokens: int = 16000
    model_retries: int = 2
    prompt_budget_chars: int = 24000
    fake_response_file: str = ""
    tool_repair: bool = False
    nemotron_fallback: bool = False
    local_thinking: bool = False

    @classmethod
    def from_env(cls, env_file=None) -> "Settings":
        # Load .env if present (like agent.py); real environment variables
        # take precedence because load_dotenv does not override by default,
        # and a missing .env file is not an error.
        load_dotenv(env_file)
        try:
            provider = os.getenv("BUGBOT_MODEL_PROVIDER", "nvidia").strip().lower()
            local = provider == "local"
            settings = cls(
                local_thinking=local and os.getenv("BUGBOT_LOCAL_THINKING") == "1",
                nemotron_fallback=not local and os.getenv("BUGBOT_NEMOTRON_FALLBACK", "0") == "1",
                tool_repair=os.getenv("BUGBOT_TOOL_REPAIR", "0") == "1",
                provider=provider,
                model=("qwen3-8b-q4_k_m" if local else
                       os.getenv("GEMINI_MODEL", "gemini-helium").strip() if provider == "gemini"
                       else os.getenv("NVIDIA_MODEL", "").strip()),
                api_key=("" if local else
                         (os.getenv("GEMINI_API_KEY", "") or os.getenv("GOOGLE_API_KEY", ""))
                         if provider == "gemini" else os.getenv("NVIDIA_API_KEY", "").strip()),
                base_url=("http://127.0.0.1:18081/v1" if local else
                          os.getenv("GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta/openai")
                          if provider == "gemini" else os.getenv("NVIDIA_BASE_URL", "https://integrate.api.nvidia.com/v1")).rstrip("/"),
                max_attempts=int(os.getenv("BUGBOT_MAX_ATTEMPTS", "6")),
            model_max_tokens=int(os.getenv("BUGBOT_MODEL_MAX_TOKENS", "16000")),
            model_retries=int(os.getenv("BUGBOT_MODEL_RETRIES", "2")),
            prompt_budget_chars=int(os.getenv("BUGBOT_PROMPT_BUDGET_CHARS", "24000")),
            fake_response_file=os.getenv("BUGBOT_FAKE_RESPONSE_FILE", ""),
                max_cost_usd=float(os.getenv("BUGBOT_MAX_COST_USD", "2.00")),
                request_timeout_s=int(os.getenv("BUGBOT_REQUEST_TIMEOUT", "300")),
                workspace_root=Path(
                    os.getenv(
                        "BUGBOT_WORKSPACE_ROOT",
                        ".bugbot/workspaces" if os.path.expanduser("~") == "~" else "~/.bugbot/workspaces",
                    )
                ).expanduser().resolve(),
                log_level=os.getenv("BUGBOT_LOG_LEVEL", "INFO").upper(),
            )
        except (TypeError, ValueError) as exc:
            raise ConfigurationError(
                f"Invalid environment configuration: {exc}"
            ) from exc

        settings.validate()
        return settings

    def validate(self) -> None:
        if self.provider not in {"nvidia", "gemini", "fake", "local"}:
            raise ConfigurationError(
                f"Unsupported model provider: {self.provider}"
            )
        if self.provider == "nvidia" and not self.model:
            raise ConfigurationError("NVIDIA_MODEL is missing.")
        if self.provider == "nvidia" and not self.api_key:
            raise ConfigurationError("NVIDIA_API_KEY is missing.")
        if self.provider == "gemini" and not self.api_key:
            raise ConfigurationError("GEMINI_API_KEY is missing.")
        if self.provider == "local":
            if self.base_url != "http://127.0.0.1:18081/v1" or self.api_key or self.model != "qwen3-8b-q4_k_m":
                raise ConfigurationError("Local Qwen requires the fixed loopback endpoint and no API key.")
        elif not self.base_url.startswith("https://"):
            raise ConfigurationError("Model API base URL must use HTTPS.")
        if not 1 <= self.max_attempts <= 10:
            raise ConfigurationError("BUGBOT_MAX_ATTEMPTS must be 1-10.")
        if self.max_cost_usd <= 0:
            raise ConfigurationError("BUGBOT_MAX_COST_USD must be positive.")
        if self.request_timeout_s <= 0:
            raise ConfigurationError("BUGBOT_REQUEST_TIMEOUT must be positive.")
        if self.log_level not in {"DEBUG", "INFO", "WARNING", "ERROR"}:
            raise ConfigurationError("Invalid BUGBOT_LOG_LEVEL.")
