"""Typed exceptions used throughout Bug-Bot."""


class BugBotError(Exception):
    """Base exception for expected application failures."""


class ConfigurationError(BugBotError):
    """Invalid or missing application configuration."""


class ModelError(BugBotError):
    """Model provider or response failure."""


class RepositoryError(BugBotError):
    """Repository operation failure."""


class PatchError(BugBotError):
    """Patch parsing, application, or rollback failure."""


class SandboxError(BugBotError):
    """Sandbox execution or isolation failure."""


class ValidationError(BugBotError):
    """Bug reproduction or fix verification failure."""


class BudgetExceededError(BugBotError):
    """Run exceeded its configured cost budget."""
