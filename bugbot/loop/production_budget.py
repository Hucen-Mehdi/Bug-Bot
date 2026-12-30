"""Cumulative production limits. A later phase can use any earlier surplus."""
import hashlib
import re
import time

from bugbot.core.errors import BugBotError

REPO_SECONDS = 3600
STALE_TURNS = 6
# Cumulative money %, wall time %, and turns held for subsequent roles.
WINDOWS = {
    "environment": (45, 55, 16),
    "reproducer": (45, 55, 16),
    "fixer": (85, 90, 4),
    "reviewer": (100, 100, 0),
}


class RepoBudget:
    def __init__(self, start, cap, steps):
        self.start, self.cap, self.steps = start, cap, steps

    def deadline(self, phase):
        return self.start + REPO_SECONDS * WINDOWS[phase][1] / 100

    def ceiling(self, phase):
        return self.cap * WINDOWS[phase][0] // 100

    def turns(self, phase, used):
        return max(0, self.steps - WINDOWS[phase][2] - used)

    def seconds(self, phase, maximum):
        left = int(self.deadline(phase) - time.monotonic())
        if left <= 0:
            raise BugBotError("Production time limit: "+phase)
        return min(maximum, left)


class Evidence:
    """Measure observed results, not the model's claims or command spelling."""
    def __init__(self):
        self.seen = set()
        self.new = set()
        self.stale = 0

    def observe(self, kind, value):
        if not value:
            return
        if kind == "result":
            value = re.sub(r"\b\d+(?:\.\d+)?(?:ms|s| seconds?)\b", "<time>", value.strip())
            value = re.sub(r"0x[0-9a-fA-F]+", "<address>", value)
        if not value:
            return
        key = kind, hashlib.sha256(value.encode()).digest()
        if key not in self.seen:
            self.seen.add(key)
            self.new.add(kind)

    def finish(self):
        self.stale = 0 if self.new else self.stale+1
        observed = sorted(self.new)
        self.new.clear()
        return observed, self.stale >= STALE_TURNS
