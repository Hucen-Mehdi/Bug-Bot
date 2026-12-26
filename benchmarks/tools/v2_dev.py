"""Run selected pinned pytest dev tasks through V2 with no gold source in the sandbox."""

import argparse
import json
import shlex
import time
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from bugbot.bench import load_tasks, select_tasks
from bugbot.core.config import Settings
from bugbot.core.errors import BugBotError
from bugbot.core.repo_repair import _settings, begin_repair
from bugbot.execution.sandbox import run_in_sandbox
from bugbot.repository.manager import clone_repository
from bugbot.repository.scan import ConfirmedFailure, _test_failures


def run_task(task, cfg, cache, image):
    command = shlex.split(task["test"])
    if command[0] == "PYTHONDONTWRITEBYTECODE=1":
        command = command[1:]
    if task["language"] != "python" or command[:3] != ["python", "-m", "pytest"]:
        raise BugBotError("Expected a Python dev pytest task")
    command.append("--verbosity=2")
    start = time.monotonic()
    folder = cfg.workspace_root / "v2" / uuid4().hex
    folder.mkdir(parents=True)
    repo = clone_repository(
        task["repo"],
        folder / "checkout",
        parent_commit=task["parent_commit"],
        fix_commit=task["fix_commit"],
        test_files=task["test_files"],
        snapshot_cache=cache / task["id"],
        deadline=start + 300,
    )
    observed = None
    for _ in range(2):
        baseline = run_in_sandbox(image, command, repo, timeout=60)
        status, tests = _test_failures("python", baseline)
        if (
            status != "test_failures"
            or not tests
            or any(node.split("::")[0] not in task["test_files"] for node in tests)
            or (observed is not None and set(tests) != observed)
        ):
            return {"status": "inconclusive", "reason": status, "requests": 0}
        observed = set(tests)
    handoff = ConfirmedFailure(repo, "python", image, tuple(command), baseline, tests, start + 300)
    return begin_repair(handoff, folder, cfg, start, 300, protected_files=task["test_files"])


def main():
    parser = argparse.ArgumentParser()
    for key in ("cache", "out", "env"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--image", required=True)
    parser.add_argument("--tasks", nargs="+", required=True)
    args = parser.parse_args()
    if len(set(args.tasks)) != len(args.tasks):
        parser.error("Duplicate task")
    tasks = select_tasks(load_tasks(Path("benchmarks/manifest.json"), "dev"), args.tasks)
    cfg = _settings(replace(Settings.from_env(args.env), workspace_root=args.out.parent.resolve()))
    with args.out.open("x", encoding="utf8") as f:
        for task in tasks:
            print("START", task["id"], cfg.model, flush=True)
            row = run_task(task, cfg, args.cache, args.image)
            row["task"] = task["id"]
            print(json.dumps(row), file=f, flush=True)
            print(
                row["task"],
                row["status"],
                row["requests"],
                row.get("seconds"),
                row.get("tokens"),
                row.get("requests_by_model"),
                flush=True,
            )
            if row["status"] in ("inconclusive", "paused"):
                break


if __name__ == "__main__":
    main()
