"""Benchmark harness: one row per task, resumable, honest numbers.

Solved means the hidden test files pass after the fix and the agent
never saw the fix commit (snapshot at parent, no git history given
to the model beyond the working tree).
"""

import json
import time
from pathlib import Path


def load_tasks(manifest_path: Path, split: str = "dev") -> list[dict]:
    manifest = json.loads(Path(manifest_path).read_text())
    tasks = [t for t in manifest["tasks"] if t.get("status") == "validated"]
    if split == "all":
        return tasks
    return [t for t in tasks if t.get("split", "dev") == split]


def summarise(rows: list[dict]) -> dict:
    solved = [r for r in rows if r["solved"]]
    costs = sorted(r["cost_usd"] for r in rows)
    times = sorted(r["seconds"] for r in rows)
    median = lambda xs: xs[len(xs) // 2] if xs else 0
    return {
        "tasks": len(rows),
        "solved": len(solved),
        "solve_rate": round(len(solved) / len(rows), 3) if rows else 0,
        "total_cost_usd": round(sum(costs), 4),
        "median_cost_usd": round(median(costs), 4),
        "median_seconds": round(median(times), 1),
    }


def run_bench(orchestrator_factory, tasks: list[dict], results_path: Path) -> dict:
    """Run tasks, appending one JSON row each; skip already-done tasks."""
    done = set()
    if Path(results_path).exists():
        for line in Path(results_path).read_text().splitlines():
            if line.strip():
                done.add(json.loads(line)["task_id"])
    rows = []
    for task in tasks:
        if task["id"] in done:
            continue
        started = time.monotonic()
        row = {"task_id": task["id"], "language": task.get("language"),
               "solved": False, "reason": "", "cost_usd": 0.0,
               "tokens": 0, "seconds": 0.0}
        try:
            record = orchestrator_factory().run(
                task["repo"], task.get("title", task["id"]),
                task["test"], task.get("image", "python:3.12-slim"),
                expected_failure=task.get("expect_in_failure", "FAILED"))
            row["solved"] = record.get("status") == "completed"
            usage = record.get("model_usage", {})
            row["cost_usd"] = usage.get("cost_usd") or 0.0
            row["tokens"] = usage.get("total_tokens") or 0
            row["reason"] = record.get("verification", "")
        except Exception as exc:  # one bad task must not kill the bench
            row["reason"] = f"{type(exc).__name__}: {exc}"[:300]
        row["seconds"] = round(time.monotonic() - started, 1)
        rows.append(row)
        with open(results_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")
    return summarise(rows)
