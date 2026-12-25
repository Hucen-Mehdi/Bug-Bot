"""Benchmark harness: one row per task, resumable, honest numbers.

Solved means the hidden test files pass after the fix and the agent
never saw the fix commit (snapshot at parent, no git history given
to the model beyond the working tree).
"""

import json
import time
from pathlib import Path


def load_tasks(manifest_path: Path, split: str = "dev") -> list[dict]:
    """Validated tasks for a split, merged with benchmarks/tasks/<id>.json.

    The manifest is only an index (id/language/repo/split/status); the
    runnable details (parent/fix commits, test command, setup, image)
    live in the per-task JSON files next to it.
    """
    manifest_path = Path(manifest_path)
    manifest = json.loads(manifest_path.read_text())
    tasks = []
    for entry in manifest["tasks"]:
        if entry.get("status") != "validated":
            continue
        if split != "all" and entry.get("split", "dev") != split:
            continue
        task = dict(entry)
        detail = manifest_path.parent / "tasks" / f"{entry['id']}.json"
        if detail.exists():
            task.update(json.loads(detail.read_text()))
            task["split"] = entry.get("split", "dev")
            task["status"] = entry["status"]
        tasks.append(task)
    return tasks


def select_tasks(tasks: list[dict], ids=None, limit=None, language=None):
    """Filter by explicit ids (order preserved), language, then limit."""
    if ids:
        if len(set(ids)) != len(ids):
            raise ValueError("Task IDs must be unique.")
        by_id = {t["id"]: t for t in tasks}
        missing = [i for i in ids if i not in by_id]
        if missing:
            raise ValueError(f"unknown task id(s): {', '.join(missing)}")
        tasks = [by_id[i] for i in ids]
    if language:
        tasks = [t for t in tasks if t.get("language") == language]
    if limit:
        tasks = tasks[:limit]
    return tasks


def summarise(rows: list[dict]) -> dict:
    solved = [r for r in rows if r["solved"]]
    costs = sorted(r["cost_usd"] for r in rows)
    times = sorted(r["seconds"] for r in rows)
    def median(xs):
        if not xs:
            return 0
        mid = len(xs) // 2
        return xs[mid] if len(xs) % 2 else (xs[mid - 1] + xs[mid]) / 2
    return {
        "tasks": len(rows),
        "solved": len(solved),
        "solve_rate": round(len(solved) / len(rows), 3) if rows else 0,
        "total_cost_usd": round(sum(costs), 4),
        "median_cost_usd": round(median(costs), 4),
        "median_seconds": round(median(times), 1),
    }


def benchmark_description(task: dict) -> str:
    """Prefer a curated pre-fix description; legacy titles are commit subjects."""
    if task.get("pre_fix_description"):
        return task["pre_fix_description"]
    paths = ", ".join(task.get("test_files") or [])
    return f"Investigate the failing tests in {paths}." if paths else "Investigate the failing test suite."


def run_bench(orchestrator_factory, tasks: list[dict], results_path: Path,
              *, resume: bool = False, settings_metadata: dict | None = None,
              snapshot_root: Path | None = None) -> dict:
    """Append fresh results, or explicitly resume an identical run."""
    results_path = Path(results_path)
    results_path.parent.mkdir(parents=True, exist_ok=True)
    run_metadata = {
        "schema": 2,
        "description_protocol": "pre_fix_description_or_test_paths",
        "task_ids": [task["id"] for task in tasks],
        "settings": settings_metadata or {},
        "uses_snapshot_cache": snapshot_root is not None,
    }
    rows = []
    done = set()
    if resume:
        with results_path.open(encoding="utf-8") as source:
            for line in source:
                if not line.strip():
                    continue
                row = json.loads(line)
                if (row.get("run_metadata") != run_metadata
                        or row.get("task_id") not in run_metadata["task_ids"]
                        or row["task_id"] in done):
                    raise ValueError("Stored benchmark rows do not match this run.")
                rows.append(row)
                done.add(row["task_id"])
    else:
        results_path.touch(exist_ok=False)
    for task in tasks:
        if task["id"] in done:
            continue
        started = time.monotonic()
        row = {"task_id": task["id"], "language": task.get("language"),
               "solved": False, "reason": "", "cost_usd": 0.0,
               "tokens": 0, "seconds": 0.0, "run_metadata": run_metadata}
        orchestrator = orchestrator_factory()
        try:
            options = {}
            if snapshot_root is not None:
                root = Path(snapshot_root).resolve()
                cached = (root / task["id"]).resolve()
                if cached.parent != root or not cached.is_dir():
                    raise ValueError("Pinned task cache directory is missing or invalid.")
                options["snapshot_cache"] = cached
            record = orchestrator.run(
                task["repo"], benchmark_description(task),
                task["test"], task.get("image", "python:3.12-slim"),
                expected_failure=task.get("expect_in_failure", "FAILED"),
                setup_command=task.get("setup"),
                parent_commit=task.get("parent_commit"),
                fix_commit=task.get("fix_commit"),
                test_files=task.get("test_files"), **options)
            row["solved"] = record.get("status") == "completed"
            usage = record.get("model_usage", {})
            row["cost_usd"] = usage.get("cost_usd") or 0.0
            row["tokens"] = usage.get("total_tokens") or 0
            row["reason"] = record.get("verification", "")
            row["phases"] = record.get("phases", {})
        except Exception as exc:  # one bad task must not kill the bench
            row["reason"] = f"{type(exc).__name__}: {exc}"[:300]
            # Failed runs still spent model tokens; read usage off the
            # gateway instead of reporting a fake 0 (bench run 1 did).
            row["phases"] = getattr(orchestrator, "last_phases", {}) or {}
            gateway = getattr(orchestrator, "gateway", None)
            if gateway is not None:
                row["tokens"] = getattr(gateway, "total_tokens", 0) or 0
                budget = getattr(gateway, "budget", None)
                if budget is not None:
                    row["cost_usd"] = round(budget.spent_usd, 6)
        row["seconds"] = round(time.monotonic() - started, 1)
        rows.append(row)
        with open(results_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")
    return summarise(rows)
