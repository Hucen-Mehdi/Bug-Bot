"""Replay saved tool calls against pinned dev checkouts, without a provider."""

import argparse
import json
import re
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
from bugbot.repository.scan import _test_failures, passed_tests


class Tape:
    def __init__(self, calls):
        self.calls = iter(calls)
        self.used = 0
        self.errors = []

    def complete(self, prompt, *, timeout_s):
        call = next(self.calls, None)
        if call is None:
            raise BugBotError("tape_end")
        self.used += 1
        if not call["ok"]:
            error = call.get("error") or ""
            self.errors.append(error_kind(error))
            if self.errors[-1] in {"empty", "truncated", "malformed_call"}:
                raise ModelError(error)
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
    # Preserve the test selection and assertions. Request named pytest outcomes
    # even when the task command includes -q, so a skipped test cannot count.
    command = ["sh", "-c", "export PYTEST_ADDOPTS=-vvv; " + task["test"]]
    baseline = run_in_sandbox(args.image, command, repo, timeout=60)
    status, names = _test_failures("python", baseline)
    row = {"task": task["id"], "stage": "baseline", "patches": 0, "verified": False}
    if (
        status != "test_failures"
        or not names
        or any(n.split("::")[0] not in task["test_files"] for n in names)
    ):
        row.update(baseline_status=status, return_code=baseline.return_code)
        return row
    expected = set(names) | passed_tests("python", baseline, require_success=False)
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
        while tools.remaining and row["patches"] < 3:
            tools.propose(tape)
            row["patches"] += 1
            result = run_in_sandbox(args.image, command, repo, timeout=60)
            witnessed = passed_tests("python", result)
            if result.passed and expected <= witnessed:
                row.update(stage="verified", verified=True, named_passes=len(witnessed))
                break
            row["stage"] = "missing_pass" if result.passed else "verification"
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
        errors=tape.errors,
        duplicates=tools.duplicates,
        available=len(calls),
        replies=tape.used,
        rejected=sum(bool(e.get("rejected")) for e in tools.trace),
    )
    return row


def error_kind(error):
    """Keep only safe categories from the saved provider messages."""
    http = re.search(r"HTTP (\d{3})", error)
    if http:
        return "http_" + http[1]
    for phrase, kind in (
        ("MALFORMED_FUNCTION_CALL", "malformed_call"),
        ("empty content", "empty"),
        ("truncated", "truncated"),
        ("timed out", "timeout"),
    ):
        if phrase in error:
            return kind
    return "provider_error"


def manifest(run, tasks):
    """Resolve every result before running any Docker tests, including zero-edit runs."""
    dev = {t["id"]: t for t in tasks if t["language"] == "python"}
    expected = {}
    for line in (run / "results.jsonl").read_text(encoding="utf8").splitlines():
        if not line.strip():
            continue
        result = json.loads(line)
        tid = result["task_id"]
        if tid not in dev or tid in expected:
            raise ValueError("Replay requires unique Python dev tasks only")
        expected[tid] = result["solved"]
    if not expected:
        raise ValueError("Empty benchmark")
    records = {}
    for path in sorted((run / "history").glob("*.json")):
        data = json.loads(path.read_bytes())["data"]
        run_id = data["run_id"]
        if not re.fullmatch("[0-9a-f]{32}", run_id):
            raise ValueError("Invalid run ID")
        state = json.loads((run / "runs-state" / run_id / "state.json").read_bytes())
        inputs = state["inputs"]
        matches = [
            tid
            for tid in expected
            if dev[tid]["repo"] == data["repository"] == inputs["repository"]
            and dev[tid].get("title", tid)
            == data["description"]
            == inputs["description"]
            and inputs["test_command"] == ["sh", "-c", dev[tid]["test"]]
        ]
        if len(matches) != 1 or matches[0] in records:
            raise ValueError("Unmatched or ambiguous saved run")
        tid = matches[0]
        if expected[tid] != (data["status"] == "completed"):
            raise ValueError("Saved status disagrees with benchmark")
        records[tid] = data["model_usage"]["call_log"]
    if set(records) != set(expected):
        raise ValueError(
            "Missing history for: " + ", ".join(sorted(set(expected) - set(records)))
        )
    return [(dev[tid], records[tid], solved) for tid, solved in expected.items()]


def run_replay(args, tasks):
    entries = manifest(args.run, tasks)
    prior = {}
    if args.resume_from:
        for line in args.resume_from.read_text(encoding="utf8").splitlines():
            row = json.loads(line)
            if row.get("stage") == "baseline":
                continue
            if row["task"] in prior:
                raise ValueError("Duplicate prior result")
            prior[row["task"]] = row
        if not prior.keys() <= {t["id"] for t, _, _ in entries}:
            raise ValueError("Prior replay belongs to a different task set")
    with args.out.open("x", encoding="utf8") as out:
        for task, calls, solved in entries:
            tid = task["id"]
            if tid in prior:
                row = prior[tid]
                if row["original"] != solved or not 0 <= row["replies"] <= len(calls):
                    raise ValueError("Inconsistent prior replay")
                row.update(
                    reused=True,
                    available=len(calls),
                    errors=[
                        error_kind(c.get("error") or "")
                        for c in calls[: row["replies"]]
                        if not c["ok"]
                    ],
                )
            else:
                with tempfile.TemporaryDirectory() as tmp:
                    row = replay(task, calls, args, Path(tmp))
                row.update(original=solved, reused=False)
            print(json.dumps(row), file=out, flush=True)
            print(
                tid, row["stage"], "reused" if row["reused"] else "replayed", flush=True
            )


def main():
    parser = argparse.ArgumentParser()
    for flag in ("cache", "run", "out"):
        parser.add_argument("--" + flag, required=True, type=Path)
    parser.add_argument("--image", required=True)
    parser.add_argument(
        "--resume-from", type=Path, help="Prior JSONL from the same run and image"
    )
    args = parser.parse_args()
    run_replay(args, load_tasks(Path("benchmarks/manifest.json"), "dev"))


if __name__ == "__main__":
    main()
