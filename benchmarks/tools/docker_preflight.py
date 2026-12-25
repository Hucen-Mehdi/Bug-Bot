"""Verify pinned Python dev regressions in Docker without a model provider."""

import argparse
import json
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from uuid import uuid4

from bugbot.agents.agents import Reproducer
from bugbot.bench import load_tasks, select_tasks
from bugbot.core.errors import BugBotError
from bugbot.core.orchestrator import normalize_test_command
from bugbot.execution.sandbox import prepare_image, remove_prepared_image
from bugbot.execution.test_runner import pytest_failure_nodes
from bugbot.repository.manager import clone_repository


def preflight(task: dict, snapshot_root: Path) -> dict:
    start = time.monotonic()
    task_id = task["id"]
    row = {"task_id": task_id, "stage": "checkout", "reproduced": False}
    prepared = None
    try:
        with tempfile.TemporaryDirectory(prefix="bugbot-preflight-") as scratch:
            cache = (snapshot_root / task_id).resolve()
            if cache.parent != snapshot_root:
                raise ValueError("Task snapshot escaped its cache directory.")
            repo = clone_repository(
                task["repo"], Path(scratch), parent_commit=task["parent_commit"],
                fix_commit=task["fix_commit"], test_files=task["test_files"],
                snapshot_cache=cache,
            )
            row["stage"] = "prepare"
            image = task.get("image", "python:3.12-slim")
            if setup := task.get("setup"):
                prepared = prepare_image(
                    image, setup, f"bugbot-preflight-{uuid4().hex}",
                    repository=repo, timeout=180,
                )
                image = prepared
            row["stage"] = "reproduce"
            result, matched = Reproducer().reproduce(
                image, normalize_test_command(task["test"]), repo,
                task["expect_in_failure"], expected_test_files=task["test_files"],
            )
            nodes = pytest_failure_nodes(result, task["test_files"])
            row.update(return_code=result.return_code, timed_out=result.timed_out,
                       failure_nodes=nodes, reproduced=matched and bool(nodes),
                       test_seconds=round(result.duration_s, 2))
            if not row["reproduced"]:
                row["diagnostic_tail"] = (result.stdout + result.stderr)[-1500:]
    except (BugBotError, OSError, ValueError) as exc:
        row["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        if prepared:
            remove_prepared_image(prepared)
        row["seconds"] = round(time.monotonic() - start, 1)
    return row


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tasks", required=True, help="Comma-separated validated Python dev IDs")
    parser.add_argument("--snapshot-root", type=Path, default=Path("logs/snapshots"))
    parser.add_argument("--workers", type=int, choices=(1, 2), default=1)
    args = parser.parse_args()
    ids = [task_id.strip() for task_id in args.tasks.split(",") if task_id.strip()]
    if not ids:
        parser.error("--tasks must contain at least one task ID")
    tasks = select_tasks(
        [task for task in load_tasks(Path("benchmarks/manifest.json"), "dev")
         if task.get("language") == "python"],
        ids,
    )
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        rows = []
        for row in pool.map(partial(preflight, snapshot_root=args.snapshot_root.resolve()), tasks):
            print(json.dumps(row), flush=True)
            rows.append(row)
    return 0 if all(row["reproduced"] for row in rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
