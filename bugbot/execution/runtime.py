"""Run the diagnostic pytest plugin inside Docker, never import project code here."""

import json
import re
from dataclasses import replace
from pathlib import Path

from bugbot.core.errors import SandboxError
from bugbot.execution.sandbox import run_in_sandbox
from bugbot.repository.scan import _JS_TEST, _test_failures

MARKER = "\nBUGBOT_TRACE="


SHAPES = {"none", "boolean", "number", "text", "container", "empty", "opaque"}


def validated_links(links, failures, controls):
    if not isinstance(links, list) or len(links) > 1200:
        raise ValueError("Invalid observation count")
    for link in links:
        if not isinstance(link, list):
            raise TypeError("Invalid observation")
        kind, path, line, extra, end, bad, good = link
        if (
            kind not in ("arc", "call", "return")
            or not isinstance(path, str)
            or not path.endswith(".py")
            or len(path) > 500
            or not isinstance(extra, str)
            or len(extra) > 500
            or any(type(v) is not int for v in (line, end, bad, good))
            or not 1 <= line <= 2000000
            or not 1 <= end <= 2000000
            or not 0 <= bad <= failures
            or not 0 <= good <= controls
            or bad + good == 0
            or (kind == "return" and extra not in SHAPES)
            or (kind == "arc" and extra != "")
            or (kind == "call" and not extra.endswith(".py"))
        ):
            raise ValueError("Invalid observation")
    return links


def parse_trace(result, tests):
    clean, marker, data = result.stderr.rpartition(MARKER)
    if not marker or len(data) > 400000:
        return {"status": "missing"}
    status, names = _test_failures("python", replace(result, stderr=clean))
    if status != "test_failures" or set(names) != set(tests):
        return {"status": "failure_changed"}
    try:
        report = json.loads(data)
        if (
            not isinstance(report, dict)
            or not isinstance(report["observed"], list)
            or set(report["observed"]) != set(tests)
        ):
            return {"status": "incomplete"}
        controls, rows = report["controls"], report["rows"]
        if (
            type(controls) is not int
            or not 0 <= controls <= 20
            or not isinstance(rows, list)
            or not 0 < len(rows) <= 2000
        ):
            return {"status": "no_evidence"}
        for row in rows:
            path, line, start, failed, passed, tick, error, returned = row
            if (
                not isinstance(path, str)
                or len(path) > 500
                or not all(type(v) is int for v in (line, start, failed, passed, tick))
                or not 1 <= failed <= len(tests)
                or not 0 <= passed <= controls
                or not 1 <= start <= line <= 2000000
                or not 1 <= tick <= 200000
                or type(returned) is not bool
                or not isinstance(error, str)
                or not re.fullmatch(r"[a-zA-Z_0-9]{0,60}", error)
            ):
                return {"status": "invalid"}
        return {
            "status": "ok",
            "rows": rows,
            "links": validated_links(report.get("links", []), len(tests), controls),
            "controls": controls,
            "failures": len(tests),
            "capped": bool(report["capped"]),
        }
    except (TypeError, KeyError, ValueError, RecursionError):
        return {"status": "invalid"}


def suite_coverage(result, language, tests):
    """Only aggregate evidence. Never attribute a whole suite to a single test."""
    status, names = _test_failures(language, result)
    if status != "test_failures" or set(names) != set(tests):
        return {"status": "failure_changed"}
    covered = {}
    if language == "go":
        for line in result.stderr.splitlines():
            m = re.fullmatch(r"(.{1,500}\.go):(\d{1,7})\.\d+,\d+\.\d+ \d+ [1-9]\d*", line)
            if m and len(covered) < 200:
                hits = covered.setdefault(m[1], [])
                if len(hits) < 100:
                    hits.append(int(m[2]))
    else:
        for line in result.stdout.splitlines():
            fields = line.removeprefix("# ").split("|")
            if len(fields) != 5 or len(covered) >= 200:
                continue
            path = fields[0].strip()
            if (
                re.fullmatch(r".{1,500}\.[cm]?js", path)
                and re.fullmatch(r"\d{1,3}(?:\.\d+)?", fields[1].strip())
                and float(fields[1]) > 0
            ):
                covered[path] = []
    return {"status": "ok" if covered else "no_evidence", "suite": covered}


def capture(image, repo, command, tests, timeout=35):
    if timeout < 1 or not tests:
        return {"status": "unavailable"}
    command = list(command)
    if command[:3] == ["python", "-m", "pytest"]:
        language = "python"
        probe = Path(__file__).with_name("pytest_probe.py").read_text(encoding="utf8")
        args = ["python", "-c", probe, json.dumps(tests), *command[3:]]
    elif command in (["node", "--test", "--test-reporter=tap"], ["sh", "-c", _JS_TEST]):
        language = "javascript"
        args = ["sh", "-c", _JS_TEST + " --experimental-test-coverage"]
    elif command == ["sh", "-c", "GOPROXY=off GOSUMDB=off go test -json -count=1 ./..."]:
        language = "go"
        args = [
            "sh",
            "-c",
            (
                "GOPROXY=off GOSUMDB=off go test -json -count=1 "
                "-coverprofile=/tmp/coverage.out ./...; status=$?; "
                "head -c 262144 /tmp/coverage.out >&2; exit $status"
            ),
        ]
    else:
        return {"status": "unavailable"}
    try:
        run = run_in_sandbox(image, args, repo, timeout=timeout, executable_tmp=language == "go")
    except (OSError, SandboxError):
        return {"status": "sandbox_error"}
    if run.timed_out:
        report = {"status": "timeout"}
    elif language == "python":
        report = parse_trace(run, tests)
    else:
        report = suite_coverage(run, language, tests)
    report["seconds"] = round(run.duration_s, 2)
    return report
