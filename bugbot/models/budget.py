"""Hard per-bug budget enforcement.

Prices are USD per 1M tokens (input, output). NVIDIA-hosted models are
free on Hussain's key, so they carry a shadow price: a conservative
paid-host estimate used only so the $2/bug challenge budget is
meaningful and comparable across models. Shadow prices are estimates,
not billed amounts; update them when a paid host is chosen.
"""

from bugbot.core.errors import BudgetExceededError

# model -> (input_usd_per_1m, output_usd_per_1m, source note)
PRICES = {
    "nvidia/nemotron-3.5-lightning-30b-a3b": (0.20, 0.60, "shadow estimate"),
    "moonshotai/kimi-k3.1-pro": (0.60, 2.50, "shadow estimate"),
    "z-ai/glm-5.3-flash": (0.30, 1.20, "shadow estimate"),
    "fake": (0.0, 0.0, "test double, no cost"),
}
DEFAULT_PRICE = (1.00, 4.00, "conservative default for unknown models")


def price_for(model: str):
    return PRICES.get(model, DEFAULT_PRICE)


def estimate_cost_usd(model: str, prompt_chars: int, max_output_tokens: int) -> float:
    """Worst-case cost of one call, reserved before the call is made."""
    in_price, out_price, _ = price_for(model)
    input_tokens = max(1, prompt_chars) + 256  # UTF-8 bytes plus chat framing
    return (input_tokens * in_price + max_output_tokens * out_price) / 1_000_000


def actual_cost_usd(model: str, prompt_tokens, completion_tokens) -> float | None:
    if prompt_tokens is None or completion_tokens is None:
        return None
    in_price, out_price, _ = price_for(model)
    return (prompt_tokens * in_price + completion_tokens * out_price) / 1_000_000


class Budget:
    """Tracks spend against a hard cap; refuses calls that may exceed it."""

    def __init__(self, max_cost_usd: float, model: str, max_output_tokens: int):
        self.max_cost_usd = max_cost_usd
        self.model = model
        self.max_output_tokens = max_output_tokens
        self.spent_usd = 0.0

    def reserve(self, prompt_chars: int, max_output_tokens: int | None = None) -> float:
        """Return the reserved worst-case cost, or raise before spending."""
        reserved = estimate_cost_usd(self.model, prompt_chars, max_output_tokens if max_output_tokens is not None else self.max_output_tokens)
        if self.spent_usd + reserved > self.max_cost_usd:
            raise BudgetExceededError(
                f"Budget exceeded: spent ${self.spent_usd:.4f}, "
                f"next call may cost ${reserved:.4f}, cap ${self.max_cost_usd:.2f}."
            )
        return reserved

    def charge(self, reserved: float, prompt_tokens=None, completion_tokens=None) -> float:
        """Charge actual cost when usage is known, else the full reserve.

        Missing usage is never charged as zero.
        """
        actual = actual_cost_usd(self.model, prompt_tokens, completion_tokens)
        charged = actual if actual is not None else reserved
        self.spent_usd += charged
        return charged
