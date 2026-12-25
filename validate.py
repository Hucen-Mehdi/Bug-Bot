"""Check one benchmark bug: its test must FAIL before the fix and PASS after.
Usage: python validate.py tasks/<name>.json
"""
import argparse
import json
import re
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

RUNS = 3
SETUP_TIMEOUT = 1200
TEST_TIMEOUT = 600


def sh(cmd, cwd=None, timeout=600):
    """Run a command, return (exit_code, output)."""
    try:
        p = subprocess.run(cmd, cwd=cwd, timeout=timeout, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, encoding="utf-8", errors="replace")
        return p.returncode, p.stdout
    except subprocess.TimeoutExpired:
        return 124, "TIMEOUT"


def must(cmd, cwd=None, timeout=600):
    code, out = sh(cmd, cwd, timeout)
    if code != 0:
        raise RuntimeError(f"command failed: {' '.join(cmd)}\n{out[-2000:]}")
    return out


def prepare(task, folder, state):
    """before = old code + new tests. after = the real fix."""
    fix = task["fix_commit"]
    must(["git", "clone", "-q", "-c", "core.autocrlf=false", task["repo"], str(folder)])
    if state == "after":
        must(["git", "checkout", "-q", fix], folder)
    else:
        must(["git", "checkout", "-q", fix + "^"], folder)
        must(["git", "checkout", "-q", fix, "--", *task["test_files"]], folder)


def run_state(task, folder, runs=RUNS):
    """Install with network on, then run the tests RUNS times with network off."""
    name = "bugbot-" + uuid.uuid4().hex[:10]
    try:
        must(["docker", "create", "--name", name, "-w", "/work", task["image"],
              "sh", "-c", "chmod -R a+rX /work 2>/dev/null || true; " + task["setup"]])
        must(["docker", "cp", f"{folder}/.", f"{name}:/work"])
        must(["docker", "start", "-a", name], timeout=SETUP_TIMEOUT)
        must(["docker", "commit", name, name])
        results = []
        for i in range(runs):
            run = f"{name}-{i}"
            results.append(sh(["docker", "run", "--name", run, "--network", "none",
                               "--memory", "4g", "--cpus", "2", "--pids-limit", "512", "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "-w", "/work",
                               name, "sh", "-c", task["test"]], timeout=TEST_TIMEOUT))
            sh(["docker", "rm", "-f", run])
        return results
    finally:
        sh(["docker", "rm", "-f", name])
        sh(["docker", "rmi", "-f", name])


def judge(task, before, after):
    """Return a list of problems. An empty list means the bug is valid."""
    problems = []
    for i, (code, out) in enumerate(before, 1):
        if code == 0:
            problems.append(f"before run {i}: tests passed, so they do not catch the bug")
        elif task["expect_in_failure"] not in out:
            problems.append(f"before run {i}: failed for the wrong reason (exit {code})")
    for i, (code, _) in enumerate(after, 1):
        if code != 0:
            problems.append(f"after run {i}: tests still fail (exit {code})")
    return problems


REQUIRED_FIELDS = ("id", "repo", "fix_commit", "test_files", "image", "setup", "test", "expect_in_failure")
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_COMMIT = re.compile(r"^[0-9a-fA-F]{7,64}$")


def load_task(path):
    """Load and validate a benchmark task file; raise ValueError if malformed."""
    try:
        task = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot read task file {path}: {exc}") from exc
    if not isinstance(task, dict):
        raise ValueError("task file must contain a JSON object")
    missing = [f for f in REQUIRED_FIELDS if f not in task]
    if missing:
        raise ValueError(f"task file is missing required field(s): {', '.join(missing)}")
    if not isinstance(task["id"], str) or not _SAFE_ID.match(task["id"]) or ".." in task["id"]:
        raise ValueError("task id must be a safe file name (letters, digits, '.', '_' or '-')")
    for field in ("repo", "image", "setup", "test", "expect_in_failure"):
        if not isinstance(task[field], str) or not task[field].strip():
            raise ValueError(f"{field} must be a non-empty string")
    if not isinstance(task["fix_commit"], str) or not _COMMIT.match(task["fix_commit"]):
        raise ValueError("fix_commit must be a Git commit hash (7-64 hex characters)")
    files = task["test_files"]
    if not isinstance(files, list) or not files or not all(isinstance(x, str) and x.strip() for x in files):
        raise ValueError("test_files must be a non-empty list of file paths")
    for name in files:
        if Path(name).is_absolute() or ".." in Path(name).parts:
            raise ValueError(f"test_files entry must be a relative path inside the repo: {name!r}")
    return task


def main(argv=None):
    parser = argparse.ArgumentParser(description="Validate one benchmark bug: tests must FAIL on the parent commit and PASS on the fix commit.")
    parser.add_argument("task", help="path to a task JSON file, e.g. tasks/more-itertools-replace.json")
    parser.add_argument("--runs", type=int, default=RUNS, help=f"repeat each state this many times (default {RUNS})")
    if isinstance(argv, (str, Path)):
        argv = [str(argv)]
    args = parser.parse_args(argv)
    if args.runs < 1:
        parser.error("--runs must be at least 1")
    try:
        task = load_task(args.task)
    except FileNotFoundError:
        print(f"error: task file not found: {args.task}", file=sys.stderr)
        return 2
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    logs = Path("logs") / task["id"]
    logs.mkdir(parents=True, exist_ok=True)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            before = Path(tmp) / "before"
            after = Path(tmp) / "after"
            prepare(task, before, "before")
            before_results = run_state(task, before, args.runs)
            prepare(task, after, "after")
            after_results = run_state(task, after, args.runs)
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"error: validation could not run: {exc}", file=sys.stderr)
        return 2
    for state, results in (("before", before_results), ("after", after_results)):
        for i, (code, out) in enumerate(results, 1):
            (logs / f"{state}-{i}.log").write_text(f"exit={code}\n{out}", encoding="utf-8")
    problems = judge(task, before_results, after_results)
    if problems:
        print(f"INVALID {task['id']}")
        for problem in problems:
            print(" -", problem)
    else:
        print(f"VALID {task['id']}: failed before, passed after ({args.runs} runs each)")
    print("logs in", logs)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
