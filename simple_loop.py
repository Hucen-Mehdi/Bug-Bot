"""Compatibility entry point for the shared Bug-Bot repair agent."""
import sys
from bugbot.loop import agent

if __name__ == "__main__":
    agent.main()
else:
    # Keep existing imports and runtime overrides on the same module.
    sys.modules[__name__] = agent
