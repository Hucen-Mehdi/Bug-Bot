"""Persistent storage for Bug-Bot execution history."""

import json
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from uuid import uuid4


class RunStore:
    def __init__(self, root: Path):
        self.root = Path(root).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = Lock()

    def save(self, data: dict) -> str:
        if not isinstance(data, dict):
            raise ValueError("Run data must be a dictionary.")

        run_id = uuid4().hex
        record = {
            "run_id": run_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "data": data,
        }

        destination = self.root / f"{run_id}.json"
        temporary = self.root / f".{run_id}.tmp"

        with self._lock:
            try:
                temporary.write_text(
                    json.dumps(record, indent=2),
                    encoding="utf-8",
                )
                temporary.replace(destination)
            finally:
                temporary.unlink(missing_ok=True)

        return run_id

    def get(self, run_id: str) -> dict:
        if not run_id or Path(run_id).name != run_id:
            raise ValueError("Invalid run ID.")

        path = self.root / f"{run_id}.json"
        if not path.is_file():
            raise FileNotFoundError("Run not found.")

        return json.loads(path.read_text(encoding="utf-8"))

    def list_runs(self) -> list[dict]:
        records = []

        for path in self.root.glob("*.json"):
            try:
                records.append(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, json.JSONDecodeError):
                continue

        return sorted(
            records,
            key=lambda item: item.get("created_at", ""),
            reverse=True,
        )
