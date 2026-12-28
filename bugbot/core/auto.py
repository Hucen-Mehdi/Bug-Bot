"""URL-only discovery, isolated repair and independent scoring."""
import contextlib
import difflib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import time
from uuid import uuid4

from dotenv import load_dotenv
import simple_loop as loop
import openmo_stream
from bugbot.core.errors import BugBotError
from bugbot.core.patch_review import review_changes
from bugbot.execution.sandbox import _ignored_entries, _remove_container, run_in_sandbox
from bugbot.execution.test_runner import TestResult
from bugbot.patches.edit import _is_test_path
from bugbot.repository.manager import clone_repository
from bugbot.repository.scan import (_test_failures, _go_cases, _go_events, _node_results,
                                     remaining_seconds, scan_checkout)


def suite_cases(language, rc, out):
    out = loop.plain_report(out)
    result = TestResult((), rc, out, "", 0, rc == 124)
    status, failures = _test_failures(language, result)
    if status not in ("test_failures", "tests_passed"):
        return [], []
    if language == "go":
        events = _go_events(out)
        return sorted(_go_cases(events, "fail")), sorted(_go_cases(events, "pass"))
    if language == "javascript":
        cases = [(ok, name) for ok, name, skip in _node_results(out) if not skip]
        if len({name for _, name in cases}) != len(cases):
            return [], []
        return sorted(n for ok, n in cases if not ok), sorted(n for ok, n in cases if ok)
    passed = re.findall(r"^(.+?\.py::.+?) PASSED(?:\s+\[|[ \t]*$)", out, re.M)
    return loop.failure_names(rc, out), sorted(passed)


def candidate_diff(before, after, language):
    allowed = {"python": {".py"}, "go": {".go"}, "javascript": {".js", ".cjs", ".mjs"}}
    paths = sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))
    chunks = []
    for name in paths:
        path = Path(name)
        if (name not in before or name not in after or _is_test_path(path)
                or path.suffix not in allowed[language] or not re.fullmatch(r"[\w./-]+", name)
                or b"\0" in before[name] or b"\0" in after[name]):
            raise BugBotError("Unsupported edit or protected file change")
        for line in difflib.diff_bytes(difflib.unified_diff, before[name].splitlines(True),
                                        after[name].splitlines(True), b"a/" + name.encode(), b"b/" + name.encode()):
            chunks.append(line if line.endswith(b"\n") else line + b"\n\\ No newline at end of file\n")
    return paths, b"".join(chunks)


def auto_repair(url, *, timeout=1200):
    if not re.fullmatch(r"https://github\.com/[\w.-]+/[\w.-]+/?", url):
        raise BugBotError("Expected a public GitHub repository URL.")
    load_dotenv(Path.cwd() / ".env")
    start = time.monotonic()
    deadline = start + timeout
    folder = Path(os.getenv("BUGBOT_WORKSPACE_ROOT") or ".bugbot").resolve() / "runs" / uuid4().hex
    folder.mkdir(parents=True)
    repo = clone_repository(url, folder / "checkout", deadline=deadline)
    commit = loop.must(["git", "-C", str(repo), "rev-parse", "HEAD"], 10).strip()
    try:
        cap = min(float(os.getenv("BUGBOT_MAX_COST_USD", ".20")), .20)
    except ValueError as exc:
        raise BugBotError("Invalid cost limit") from exc
    if not cap > 0:
        raise BugBotError("A positive cost limit is required.")
    stats = dict(model_requests=0, cost_cap_usd=cap, estimated_usd=0, held_usd=0)

    def log(event):
        kind = event.get("event")
        if kind == "request":
            stats["model_requests"] += 1
        if kind == "usage":
            stats["estimated_usd"] = event["spent_nano"] / 1e9
        if kind in ("timeout_reserve", "request_rejected"):
            stats["held_usd"] += event["held_nano"] / 1e9
        with (folder / "events.jsonl").open("a", encoding="utf8") as f:
            f.write(json.dumps(event) + "\n")

    def attempt(h):
        lang = h.language
        red, green = suite_cases(lang, h.baseline.return_code, h.baseline.stdout)
        if not red or not set(h.tests).issubset(red):
            raise BugBotError("No complete named failure report")
        if not os.environ.get("OPENMO_API_KEY"):
            raise BugBotError("Missing OPENMO_API_KEY")
        task = dict(language=lang, test=shlex.join(h.command), baseline=red,
                    suite_report=lambda rc, out: suite_cases(lang, rc, out),
                    test_files=[])
        work = folder / "candidate"
        shutil.copytree(repo, work, ignore=_ignored_entries)
        box = "bb-auto-" + uuid4().hex
        try:
            loop.must(["docker", "run", "-d", "--pull=never", "--network", "none", "--name", box,
                       "--memory", "2g", "--cpus", "2", "--pids-limit", "256", "--cap-drop", "ALL",
                       "--security-opt", "no-new-privileges", "-w", "/workspace",
                       "-e", "HOME=/tmp", "-e", "PYTHONDONTWRITEBYTECODE=1",
                       h.image, "sleep", str(timeout)], 30)
            loop.must(["docker", "cp", str(work) + "/.", box + ":/workspace"], 45)
            before = loop.container_tree(box)
            with contextlib.redirect_stdout(None):
                reason, steps, tokens = loop.agent("deepseek-v4-pro", task, box, log, 1,
                    cost_cap=cap, transport=openmo_stream.send,
                    max_seconds=remaining_seconds(deadline, 990) - 90)
            after = loop.container_tree(box)
        finally:
            _remove_container(box)
        paths, diff = candidate_diff(before, after, lang)
        record = dict(stop=reason, steps=steps, tokens=tokens, changed=paths, verified=False)
        if not paths:
            return record
        flags = review_changes(before, after, paths, red + green)
        if flags:
            log(dict(event="review_required", findings=flags))
            record.update(stop="review_required", findings=flags)
            return record
        for name in paths:
            target = work / name
            if target.read_bytes() != before[name]:
                raise BugBotError("Source did not match checkout")
            target.write_bytes(after[name])
        result = run_in_sandbox(h.image, list(h.command), work,
                                timeout=remaining_seconds(deadline, 120), executable_tmp=lang == "go")
        (folder / "verification.log").write_text(result.stdout + "\n" + result.stderr, encoding="utf8")
        failed, passed = suite_cases(lang, result.return_code, result.stdout)
        if result.passed and not failed and set(red + green) <= set(passed):
            subprocess.run(["git", "-C", str(repo), "apply", "--check", "-"], input=diff,
                           capture_output=True, timeout=15, check=True)
            (folder / "fix.diff").write_bytes(diff)
            record.update(verified=True, passed=len(passed), patch=str(folder / "fix.diff"))
        return record

    def repair(h):
        try:
            return attempt(h)
        except (BugBotError, OSError, subprocess.SubprocessError, RuntimeError, ValueError) as exc:
            return dict(verified=False, stop="repair_error", error=type(exc).__name__)

    rows = scan_checkout(repo, deadline=deadline, on_reproduced=repair)
    verified = any(row.get("repair", {}).get("verified") for row in rows)
    status = ("verified" if verified else "no_reproduced_failure" if rows and
              all(row["status"] == "tests_passed" for row in rows) else "unverified")
    report = dict(status=status, repository=url, commit=commit, directory=str(folder),
                  discovery=rows, seconds=round(time.monotonic()-start, 2), **stats)
    (folder / "report.json").write_text(json.dumps(report, indent=2), encoding="utf8")
    return report
