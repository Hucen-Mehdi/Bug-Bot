"""Replay saved tool calls against pinned dev checkouts, without a provider."""

import argparse
import json
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

from bugbot.agents.repair_tools import RepairTools, visible
from bugbot.bench import load_tasks
from bugbot.core.errors import BugBotError, ModelError
from bugbot.execution.sandbox import run_in_sandbox
from bugbot.repository.inspector import inspect_repository
from bugbot.repository.manager import clone_repository
from bugbot.repository.scan import _test_failures


class Tape:
    def __init__(self, calls):
        self.calls = iter(calls)
        self.used = 0

    def complete(self, prompt, *, timeout_s):
        call = next(self.calls, None)
        if call is None:
            raise BugBotError("tape_end")
        self.used += 1
        if not call["ok"]:
            if "empty content" in call["error"] or "truncated" in call["error"]:
                raise ModelError(call["error"])
            raise BugBotError("provider_error")
        return SimpleNamespace(content=call["content"])


def replay(task, calls, args, tmp):
    repo = clone_repository(
        task["repo"],
        tmp,
        parent_commit=task["parent_commit"],
        fix_commit=task["fix_commit"],
        test_files=task["test_files"],
        snapshot_cache=args.cache / task["id"],
    )
    command = ["sh", "-c", task["test"]]
    baseline = run_in_sandbox(args.image, command, repo, timeout=60)
    status, names = _test_failures("python", baseline)
    row = {"task": task["id"], "stage": "baseline", "patches": 0, "verified": False}
    if (
        status != "test_failures"
        or not names
        or any(n.split("::")[0] not in task["test_files"] for n in names)
    ):
        return row
    files = {
        i.path: (repo / i.path).read_text(encoding="utf8", errors="replace")
        for i in inspect_repository(repo)
        if visible(repo, i.path)
    }
    tape = Tape(calls)
    tools = RepairTools(
        repo,
        files,
        task["test_files"],
        "",
        "",
        [],
        SimpleNamespace(max_attempts=3, prompt_budget_chars=24000),
        [],
        time.monotonic() + 180,
    )
    try:
        while tools.remaining:
            tools.propose(tape)
            row["patches"] += 1
            result = run_in_sandbox(args.image, command, repo, timeout=60)
            if result.passed:
                row.update(stage="verified", verified=True)
                break
            row["stage"] = "verification"
            tools.failed_test(result.stdout[-1000:])
            if result.timed_out:
                row["stage"] = "timeout"
                break
    except BugBotError as exc:
        if not row["patches"]:
            row["stage"] = (
                "provider" if str(exc) == "provider_error" else "no_valid_edit"
            )
    row.update(
        replies=tape.used, rejected=sum(bool(e.get("rejected")) for e in tools.trace)
    )
    return row


def main():
    parser = argparse.ArgumentParser()
    for flag in ("cache", "run", "out"):
        parser.add_argument("--" + flag, required=True, type=Path)
    parser.add_argument("--image", required=True)
    args = parser.parse_args()
    tasks = load_tasks(Path("benchmarks/manifest.json"), "dev")
    with args.out.open("x", encoding="utf8") as out:
        for path in sorted((args.run / "history").glob("*.json")):
            data = json.loads(path.read_bytes())["data"]
            matches = [
                t
                for t in tasks
                if t["language"] == "python"
                and t["repo"] == data["repository"]
                and (args.run / t["id"]).is_dir()
            ]
            if len(matches) != 1:
                continue
            with tempfile.TemporaryDirectory() as tmp:
                row = replay(
                    matches[0], data["model_usage"]["call_log"], args, Path(tmp)
                )
            row["original"] = data["status"] == "completed"
            print(json.dumps(row), file=out, flush=True)
            print(row, flush=True)


if __name__ == "__main__":
    main()
