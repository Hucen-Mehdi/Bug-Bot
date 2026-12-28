"""Detect and reproduce existing functional test failures without a model."""

import hashlib
import json
import re
import tempfile
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from uuid import uuid4

from bugbot.core.errors import BugBotError
from bugbot.execution.sandbox import (
    prepare_image,
    remove_prepared_image,
    run_in_sandbox,
)
from bugbot.execution.test_runner import TestResult
from bugbot.repository.adapters import ADAPTERS
from bugbot.repository.manager import clone_repository

# Built-in test commands are chosen by Bug-Bot. CI commands and package
# scripts are never accepted as instructions for this scan.
_JS_TEST = (
    "NODE_PATH=/opt/bugbot-js/node_modules node --test --test-reporter=tap"
)


@dataclass(frozen=True, slots=True)
class ConfirmedFailure:
    repository: Path
    language: str
    image: str
    command: tuple[str, ...]
    baseline: TestResult
    tests: tuple[str, ...]
    deadline: float


def _is_file(root: Path, name: str) -> bool:
    path = root / name
    return path.is_file() and not path.is_symlink()


def _plan(repo: Path, language: str) -> tuple[str | None, list[str]]:
    """Prepare only dependencies needed by the supported root layout."""
    if language == "python":
        install = ["python -m pip install -q pytest"]
        if _is_file(repo, "requirements.txt"):
            install.append("python -m pip install -q -r requirements.txt")
        if any(_is_file(repo, name) for name in ("setup.py", "pyproject.toml")):
            install.append("python -m pip install -q -e .")
        return " && ".join(install), ["python", "-m", "pytest", "-v", "-p", "no:cacheprovider"]
    if language == "javascript":
        if _is_file(repo, "package-lock.json"):
            command = (
                "mkdir -p /opt/bugbot-js && cp package.json package-lock.json /opt/bugbot-js/ "
                "&& cd /opt/bugbot-js && npm ci --ignore-scripts --no-audit --no-fund"
            )
            return command, ["sh", "-c", _JS_TEST]
        return None, ["node", "--test", "--test-reporter=tap"]
    # Docker commits exclude the disposable workspace mount. Keep generated
    # checksums beside an identical module file in the prepared image.
    if not (repo / "go.sum").exists() and not (repo / "vendor").exists() and not (repo / "go.work").exists():
        prepare = (
            "mkdir /opt/bugbot-go && cp go.mod /opt/bugbot-go/go.mod "
            "&& go mod download -modfile=/opt/bugbot-go/go.mod all "
            "&& cmp go.mod /opt/bugbot-go/go.mod"
        )
        # Nested go run inherits GOFLAGS. Allow test artifacts on a disposable
        # copy only, keeping the actual checkout and verification mount intact.
        test = ('work=$(mktemp -d) || exit 1; '
                """trap 'rm -rf -- "$work"' EXIT; """
                'cp -R . "$work/" && cd "$work" && '
                "GOPROXY=off GOSUMDB=off GOFLAGS='-mod=readonly "
                "-modfile=/opt/bugbot-go/go.mod' go test -json -count=1 ./...")
        return prepare, ["sh", "-c", test]
    return "go mod download", ["sh", "-c", "GOPROXY=off GOSUMDB=off go test -json -count=1 ./..."]


def _test_failures(language: str, result: TestResult) -> tuple[str, tuple[str, ...]]:
    if result.timed_out:
        return "test_timeout", ()
    output = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", (result.stdout + "\n" + result.stderr)[-64000:])
    if language == "go" and "missing go.sum entry for " in output:
        return "test_infrastructure_failed", ()
    if language == "go" and any(line.startswith("{") for line in result.stdout.splitlines()):
        events = _go_events(result.stdout)
        failed = _go_cases(events, "fail")
        failed_packages = {event.get("Package") for event in events
                           if event.get("Action") in {"fail", "build-fail"} and not event.get("Test")}
        test_packages = {name.split("::", 1)[0] for name in failed}
        if failed_packages - test_packages or result.return_code not in (0, 1):
            return "test_infrastructure_failed", ()
        if result.return_code == 0:
            return ("tests_passed" if _go_cases(events, "pass") else "no_tests"), ()
        return ("test_failures", failed[:20]) if failed else ("unclassified_test_failure", ())
    if language == "python":
        pattern = r"^(?:FAILED[ \t]+|SUBFAILED\([^\r\n]*\)[ \t]*(?:\r?\n)?[ \t]*)([^:\r\n ]+::[^\r\n]+?)(?=[ \t]+-[ \t]+|\r?$)"
        from bugbot.repository.pytest_imports import import_setup_error
        if import_setup_error(output):
            return "test_infrastructure_failed", ()
        infra = r"^ERROR collecting "
        no_tests = result.return_code == 5
    elif language == "javascript":
        pattern = r"^not ok \d+ - (.+)$"
        infra = r"\b(?:ERR_MODULE_NOT_FOUND|MODULE_NOT_FOUND|ERR_PACKAGE_PATH_NOT_EXPORTED)\b"
        no_tests = bool(re.search(r"^# tests 0$", output, re.MULTILINE))
        node_rows = _node_results(result.stdout)
        counts = Counter(name for _, name, _ in node_rows)
        if result.return_code == 1 and any(
            not ok and not ignored and counts[name] > 1 for ok, name, ignored in node_rows
        ):
            return "ambiguous_test_identity", ()
    else:
        pattern = r"^[ \t]*--- FAIL: (\S+)"
        infra = r"\b(?:build failed|setup failed|no required module provides package|module lookup disabled|missing go.sum entry)\b"
        no_tests = "[no test files]" in output and not re.search(r"^ok[ \t]", output, re.MULTILINE)
    if no_tests:
        return "no_tests", ()
    if re.search(infra, output, re.MULTILINE):
        return "test_infrastructure_failed", ()
    if result.return_code == 0:
        return "tests_passed", ()
    if result.return_code != 1:
        return "test_infrastructure_failed", ()
    failures = tuple(dict.fromkeys(
        name.strip()[:240] for name in re.findall(pattern, output, re.MULTILINE) if name.strip()
    ))[:20]
    if not failures:
        return "unclassified_test_failure", ()
    return "test_failures", failures


def _go_events(output: str) -> list[dict]:
    events = []
    for line in output.splitlines():
        if line.startswith("{"):
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict):
                events.append(event)
    return events


def _go_cases(events: list[dict], action: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(
        f"{event['Package']}::{event['Test']}"
        for event in events if event.get("Action") == action
        and isinstance(event.get("Package"), str) and isinstance(event.get("Test"), str)
    ))


def _node_results(output: str) -> list[tuple[bool, str, bool]]:
    rows = []
    for outcome, title in re.findall(r"^(ok|not ok) \d+ - (.+)$", output, re.MULTILINE):
        name, *directive = re.split(r"\s+#\s+(?:SKIP|TODO)\b", title, maxsplit=1,
                                    flags=re.IGNORECASE)
        rows.append((outcome == "ok", name.strip(), bool(directive)))
    return rows


def passed_tests(language: str, result: TestResult) -> set[str]:
    """Extract explicit passes, excluding skip and todo records."""
    if result.return_code != 0 or result.timed_out:
        return set()
    if language == "go":
        return set(_go_cases(_go_events(result.stdout), "pass"))
    if language == "python":
        return set(re.findall(r"^([^\r\n ]+::[^\r\n]+?) PASSED(?:\s+\[|[ \t]*$)",
                              result.stdout, re.MULTILINE))
    rows = _node_results(result.stdout)
    counts = Counter(name for _, name, _ in rows)
    return {name for ok, name, ignored in rows if ok and not ignored and counts[name] == 1}


def scan_checkout(repo: Path, *, deadline: float, language: str | None = None,
                  on_reproduced: Callable[[ConfirmedFailure], dict] | None = None) -> list[dict]:
    """Use supported root manifests, then verify that failures repeat."""
    detected = [
        name for name, spec in ADAPTERS.items()
        if any(_is_file(repo, marker) for marker in spec["detect"])
    ]
    selected = [language] if language else detected
    if not selected:
        return [{"status": "unsupported_root_layout"}]
    reports = []
    for name in selected:
        if name not in detected:
            reports.append({"language": name, "status": "unsupported_root_layout"})
            continue
        report = {"language": name}
        reports.append(report)
        prepare, command = _plan(repo, name)
        image = ADAPTERS[name]["image"]
        tag = f"bugbot-scan-{uuid4().hex}"
        prepared = False
        stage = "prepare"
        try:
            if prepare:
                prepare_image(image, prepare, tag, repository=repo,
                              timeout=remaining_seconds(deadline, 180))
                image = tag
                prepared = True
            stage = "test"
            options = {"executable_tmp": True} if name == "go" else {}
            first = run_in_sandbox(image, command, repo, timeout=remaining_seconds(deadline, 90), **options)
            status, failures = _test_failures(name, first)
            report.update(status=status, test_seconds=round(first.duration_s, 2))
            if status in {"unclassified_test_failure", "test_infrastructure_failed"}:
                report["detail"] = (first.stderr or first.stdout)[-400:]
            if failures:
                stage = "confirm"
                again = run_in_sandbox(image, command, repo, timeout=remaining_seconds(deadline, 90), **options)
                confirmed_status, confirmed_failures = _test_failures(name, again)
                if confirmed_status == "test_failures" and set(failures) == set(confirmed_failures):
                    report.update(status="reproduced", tests=list(failures))
                    if on_reproduced is not None:
                        stage = "repair"
                        handoff = ConfirmedFailure(repo, name, image, tuple(command), again, failures, deadline)
                        report["repair"] = on_reproduced(handoff)
                        return reports
                else:
                    report.update(status="unconfirmed_failure", confirmation=confirmed_status)
        except (BugBotError, OSError) as exc:
            report.update(status=f"{stage}_failed", detail=str(exc)[:240])
        finally:
            if prepared:
                remove_prepared_image(tag)
    return reports


def remaining_seconds(deadline: float, cap: int) -> float:
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise BugBotError("Repository scan time budget exhausted.")
    return min(cap, seconds)


def scan_repository(repo_url: str, *, language: str | None = None, timeout: int = 300) -> dict:
    import subprocess

    start = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="bugbot-scan-") as tmp:
        repo = clone_repository(repo_url, Path(tmp), deadline=start + timeout)
        commit = subprocess.check_output(
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            text=True, timeout=remaining_seconds(start + timeout, 10),
        ).strip()
        results = scan_checkout(repo, deadline=start + timeout, language=language)
    for entry in results:
        if entry.get("status") == "reproduced":
            signature = "\0".join((repo_url, commit, entry["language"], *sorted(entry["tests"])))
            entry["fingerprint"] = hashlib.sha256(signature.encode()).hexdigest()
    return {"commit": commit, "results": results, "model_requests": 0,
            "seconds": round(time.monotonic() - start, 2)}
