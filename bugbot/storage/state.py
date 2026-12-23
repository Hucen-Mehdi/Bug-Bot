"""Append-only run events + atomic state snapshot (Step 7).

A run can be killed at any point; `bugbot resume <run_id>` reads the
snapshot and continues from the recorded inputs without re-spending
on completed steps.
"""

import json
import os
from datetime import datetime, timezone
from pathlib import Path


class RunStateStore:
    def __init__(self, root: Path, run_id: str):
        self.dir = Path(root) / run_id
        self.dir.mkdir(parents=True, exist_ok=True)
        self.run_id = run_id

    def event(self, kind: str, data: dict | None = None):
        record = {"at": datetime.now(timezone.utc).isoformat(),
                  "kind": kind, "data": data or {}}
        with open(self.dir / "events.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record) + "\n")
            fh.flush()
            os.fsync(fh.fileno())

    def snapshot(self, state: dict):
        tmp = self.dir / ".state.tmp"
        tmp.write_text(json.dumps(state, indent=2, default=str), encoding="utf-8")
        tmp.replace(self.dir / "state.json")

    @classmethod
    def load(cls, root: Path, run_id: str) -> dict:
        path = Path(root) / run_id / "state.json"
        if not path.is_file():
            raise FileNotFoundError(f"No saved state for run {run_id}")
        return json.loads(path.read_text(encoding="utf-8"))
