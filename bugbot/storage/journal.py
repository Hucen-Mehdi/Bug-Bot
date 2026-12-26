"""Crash-safe per-run journal. Replay pure tool actions, never completed external calls."""

import hashlib
import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from bugbot.core.errors import BugBotError, ModelError
from bugbot.models.gateway import ModelResponse


class Paused(BugBotError):
    """Wait for explicit resume after a transient provider error."""


def digest(text):
    return hashlib.sha256(text.encode("utf8")).hexdigest()


@contextmanager
def journal(directory: Path):
    # Use a separate SQLite connection as an OS-released single-writer lease.
    lock = sqlite3.connect(directory / "lease.sqlite", timeout=0)
    try:
        try:
            lock.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as exc:
            raise BugBotError("Run is already active or unavailable.") from exc
        db = sqlite3.connect(directory / "run.sqlite")
        try:
            db.execute("CREATE TABLE IF NOT EXISTS state (id INTEGER PRIMARY KEY, data TEXT)")
            yield Journal(db)
        finally:
            db.close()
    finally:
        lock.close()


class Journal:
    def __init__(self, db):
        self.db = db
        row = db.execute("SELECT data FROM state WHERE id = 1").fetchone()
        self.state = json.loads(row[0]) if row else {}
        self.cursor = 0
        self.started = time.monotonic()

    def save(self):
        now = time.monotonic()
        self.state["seconds"] = self.state.get("seconds", 0) + now - self.started
        self.started = now
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO state VALUES (1, ?)",
                (json.dumps(self.state, allow_nan=False),),
            )

    def bind(self, gateway, fallback=None):
        self.fallback = fallback
        if self.state.get("switched"):
            if not fallback or fallback.budget.model != self.state["switched"]["model"]:
                raise BugBotError("Resume needs the previously selected fallback.")
            gateway, self.fallback = fallback, None
        self.gateway = gateway
        gateway.budget.spent_usd = self.state["cost"]
        self.cursor = 0

    def complete(self, prompt, *, timeout_s):
        state, gateway = self.state, self.gateway
        fingerprint = digest(prompt)
        if self.cursor < len(state["actions"]):
            previous = state["actions"][self.cursor]
            if previous["prompt"] != fingerprint:
                raise BugBotError("Replay diverged. No new request sent.")
            self.cursor += 1
            if "error" in previous:
                raise ModelError(previous["error"])
            return ModelResponse(
                previous["reply"], previous.get("model", state["model"]), 0, 0, 0, "replayed"
            )

        if state["requests"] >= state["request_cap"]:
            raise BugBotError("Run request cap reached.")
        # Reserve before dispatch. An interrupted or unmetered request is never free.
        reserve = gateway.budget.reserve(4 * (len(prompt.encode("utf8")) + 256))
        state["cost"] = gateway.budget.spent_usd + reserve
        state["requests"] += 1
        model = gateway.budget.model
        counts = state.setdefault("requests_by_model", {})
        counts[model] = counts.get(model, 0) + 1
        started = time.monotonic()
        state["inflight"] = True
        self.save()
        try:
            response = gateway.complete(prompt, timeout_s=timeout_s)
        except ModelError as exc:
            state["incomplete"] = True
            state["inflight"] = False
            message = str(exc)
            if any(k in message for k in ("HTTP 429", "HTTP 5", "timed out", "request failed")):
                if self.fallback is not None:
                    self.gateway, self.fallback = self.fallback, None
                    self.gateway.budget.spent_usd = state["cost"]
                    state["switched"] = {
                        "model": self.gateway.budget.model,
                        "reason": message,
                        "request": state["requests"],
                    }
                    self.save()
                    left = int(timeout_s - (time.monotonic() - started))
                    if left > 0 and state["requests"] < state["request_cap"]:
                        return self.complete(prompt, timeout_s=left)
                raise Paused(message) from exc
            state["actions"].append({"prompt": fingerprint, "error": message})
            self.cursor += 1
            self.save()
            raise

        state["inflight"] = False
        state["cost"] = gateway.budget.spent_usd
        state["tokens"] += response.total_tokens or 0
        state["incomplete"] |= gateway.usage_incomplete or response.total_tokens is None
        state["actions"].append({"prompt": fingerprint, "reply": response.content, "model": model})
        self.cursor += 1
        self.save()
        return response
