"""Centralized, validated Bug-Bot configuration."""

import os
from dataclasses import dataclass
from pathlib import Path

from bugbot.core.errors import ConfigurationError


@dataclass(frozen=True, slots=True)
class Settings:
    provider: str
    model: str
    api_key: str
    base_url: str
    max_attempts: int
    max_cost_usd: float
    request_timeout_s: int
    workspace_root: Path
    log_level: str

    @classmethod
    def from_env(cls) -> "Settings":
        try:
            settings = cls(
                provider=os.getenv("BUGBOT_MODEL_PROVIDER", "nvidia").strip().lower(),
                model=os.getenv("NVIDIA_MODEL", "").strip(),
                api_key=os.getenv("NVIDIA_API_KEY", "").strip(),
                base_url=os.getenv(
                    "NVIDIA_BASE_URL",
                    "https://integrate.api.nvidia.com/v1",
                ).rstrip("/"),
                max_attempts=int(os.getenv("BUGBOT_MAX_ATTEMPTS", "3")),
                max_cost_usd=float(os.getenv("BUGBOT_MAX_COST_USD", "2.00")),
                request_timeout_s=int(os.getenv("BUGBOT_REQUEST_TIMEOUT", "120")),
                workspace_root=Path(
                    os.getenv(
                        "BUGBOT_WORKSPACE_ROOT",
                        str(Path.home() / ".bugbot" / "workspaces"),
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
        if self.provider != "nvidia":
            raise ConfigurationError(
                f"Unsupported model provider: {self.provider}"
            )
        if not self.model:
            raise ConfigurationError("NVIDIA_MODEL is missing.")
        if not self.api_key:
            raise ConfigurationError("NVIDIA_API_KEY is missing.")
        if not self.base_url.startswith("https://"):
            raise ConfigurationError("Model API base URL must use HTTPS.")
        if not 1 <= self.max_attempts <= 10:
            raise ConfigurationError("BUGBOT_MAX_ATTEMPTS must be 1-10.")
        if self.max_cost_usd <= 0:
            raise ConfigurationError("BUGBOT_MAX_COST_USD must be positive.")
        if self.request_timeout_s <= 0:
            raise ConfigurationError("BUGBOT_REQUEST_TIMEOUT must be positive.")
        if self.log_level not in {"DEBUG", "INFO", "WARNING", "ERROR"}:
            raise ConfigurationError("Invalid BUGBOT_LOG_LEVEL.")
