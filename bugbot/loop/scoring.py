"""Benchmark suite identity checks and failure diagnostics."""
from collections import Counter
import json
import re

from .context import clip


def plain_report(output):
    return re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", output)


def unittest_cases(code, output):
    output = plain_report(output)
    total = re.search(r"^Ran (\d+) tests? in ", output, re.M)
    if not total or not int(total[1]) or code not in (0, 1):
        return [], []
    if re.search(r"^ERROR: |^FAIL: .*_FailedTest", output, re.M):
        return [], []
    red = re.findall(r"^FAIL: (.+)$", output, re.M)
    green = re.findall(r"^(.+?) \.\.\. ok$", output, re.M)
    if len(red) + len(green) != int(total[1]):
        return [], []
    end = f"FAILED (failures={len(red)})" if red else "OK"
    if not output.rstrip().endswith(end) or bool(code) != bool(red):
        return [], []
    return sorted(red), sorted(green)


def uses_unittest(task):
    return bool(re.search(r"(?:^|\s)-m\s+unittest(?:\s|$)", task.get("test", "")))


def progress_line(step, code, command):
    # Console encoding must never abort a run. The JSONL retains the full reply.
    preview = command.partition("\n")[0][:80].encode("ascii", "backslashreplace").decode()
    print(f"  step {step}: exit {code}: {preview}", flush=True)


def failure_names(code, output):
    """Fail closed on collection errors, skipped reproduction or truncated IDs."""
    from bugbot.repository.pytest_imports import import_setup_error
    if code != 1 or import_setup_error(plain_report(output)):
        return []
    lines = plain_report(output).splitlines()
    ids = [m[1] for line in lines if (m := re.fullmatch(
        r"(.+?\.py::.+) FAILED(?:\s+\[\s*\d+%\])?\s*", line))]
    # pytest reports each failing subtest separately under its parent node ID.
    ids.extend(m[1] for line in lines if (m := re.match(
        r"SUBFAILED(?:\(.*\))? (.+?\.py::.+?)(?: - |$)", line)))
    count = re.search(r"\b(\d+) failed\b", lines[-1] if lines else "")
    if not count or len(ids) != int(count[1]):
        return []
    if re.search(r"\b\d+ errors?\b", lines[-1]):
        return []
    return sorted(set(ids))


def check_command(task):
    cmd = task["test"]
    if task.get("suite_report"):
        return cmd
    if uses_unittest(task):
        if "-v" in cmd.split() or "--verbose" in cmd.split():
            return cmd
        return re.sub(r"(-m\s+unittest)\b", r"\1 -v", cmd, count=1)
    if task.get("language") == "javascript":
        if cmd.startswith("npx ava ") and "--tap" not in cmd.split():
            return cmd + " --tap"
        if cmd.startswith("npx mocha "):
            return cmd + " --reporter json"
        if re.fullmatch(r"node [\w./-]+\.js", cmd):
            # Only preload QUnit when the script actually imports its reporter.
            plain_node = f"if ! grep -q 'qunit-extras' -- {cmd[5:]}; then exec {cmd}; fi; "
            # Subscribe to QUnit events without changing tests or their argv.
            return plain_node + r"""node -e 'require("qunit-extras").testDone(t=>console.log("\nQUNIT "+JSON.stringify([t.module,t.name,t.failed])));require(process.argv[1])' "$PWD/""" + cmd[5:] + '"'
        if cmd.startswith("npx jest "):
            return cmd + " --runInBand --json"
        return cmd
    return cmd if task.get("language") == "go" else cmd + " --verbosity=2"


def javascript_cases(task, code, out):
    """Return failing and passing IDs only for complete, unambiguous test reports."""
    if code not in range(0, 126):
        return [], []
    out = plain_report(out)
    if (task["test"].startswith("npx ava ") or
            (re.fullmatch(r"node [\w./-]+\.js", task["test"]) and out.startswith("TAP version "))):
        # Flat TAP reporters can omit the dash. Ordinals disambiguate repeated assertions.
        plans = re.findall(r"^1\.\.(\d+)$", out, re.M)
        if len(plans) != 1 or not out.startswith("TAP version ") or re.search(
                r"(?m)^(?:Bail out!|# Subtest:)|^ +(?:not )?ok \d+", out):
            return [], []
        failed, passed = [], []
        for match in re.finditer(r"^(not )?ok (\d+) (?:- )?(.+)$", out, re.M):
            if int(match[2]) != len(failed) + len(passed) + 1 or re.search(
                    r" # (SKIP|TODO)\b", match[3], re.I):
                return [], []
            (failed if match[1] else passed).append(f"{match[2]} - {match[3]}")
        for field, count in (("tests", len(failed) + len(passed)), ("pass", len(passed)),
                             ("fail", len(failed))):
            if any(int(n) != count for n in re.findall(rf"^# {field}\s+(\d+)\s*$", out, re.M)):
                return [], []
        if len(failed) + len(passed) != int(plans[0]):
            return [], []
    elif task["test"].startswith("npx mocha "):
        try:
            report = json.loads(out)
            failed = [item["fullTitle"] for item in report["failures"]]
            passed = [item["fullTitle"] for item in report["passes"]]
            stats = report["stats"]
            if (stats["failures"] != len(failed) or stats["passes"] != len(passed)
                    or stats["tests"] != len(failed) + len(passed) + stats["pending"]):
                return [], []
        except (ValueError, KeyError, TypeError):
            return [], []
    elif task["test"].startswith("node ") and not task["test"].startswith("node --test "):
        failed, passed = [], []
        summary = re.findall(r"PASS: (\d+) +FAIL: (\d+) +TOTAL: (\d+)", out)
        try:
            (green, red, total), = summary
            failures = 0
            for line in out.splitlines():
                if line.startswith("QUNIT "):
                    module, name, count = json.loads(line[6:])
                    failures += count
                    (failed if count else passed).append(f"{module} / {name}")
            if int(red) != failures or int(total) != int(green) + failures:
                return [], []
        except (ValueError, TypeError):
            return [], []
    elif task["test"].startswith("npx jest "):
        try:
            reports = [json.loads(line) for line in out.splitlines() if line.startswith("{")]
            report, = reports
            suites = report["testResults"]
            cases = [case for suite in suites for case in suite["assertionResults"]]
            failed = [c["fullName"] for c in cases if c["status"] == "failed"]
            passed = [c["fullName"] for c in cases if c["status"] == "passed"]
            if (report["numRuntimeErrorTestSuites"] or report["numTotalTests"] != len(cases)
                    or report["numFailedTests"] != len(failed)
                    or report["numPassedTests"] != len(passed)
                    or report["success"] != (code == 0)):
                return [], []
        except (ValueError, KeyError, TypeError):
            return [], []
    elif task["test"].startswith("npx tap "):
        if not out.startswith("TAP version ") or re.search(r"(?m)^\s*Bail out!", out):
            return [], []
        # Each nested suite has its own plan. Count leaf assertions only.
        stack = [[None, 0, None, False]]
        failed, passed = [], []
        for line in out.splitlines():
            depth = len(stack) - 1
            if line.startswith("    " * depth + "# Subtest: "):
                stack.append([line.strip()[11:], 0, None, False])
                continue
            plan = re.fullmatch(r"( *)1\.\.(\d+)", line)
            if plan:
                if len(plan[1]) != depth * 4 or stack[-1][2] is not None:
                    return [], []
                stack[-1][2] = int(plan[2])
                continue
            result = re.fullmatch(r"( *)(not )?ok (\d+) - (.+)", line)
            if not result:
                continue
            red = bool(result[2])
            name = result[4].split(" # time=")[0]
            if len(result[1]) == depth * 4:
                label = " / ".join([frame[0] for frame in stack[1:]] + [name])
                (failed if red else passed).append(label)
            elif depth and len(result[1]) == (depth - 1) * 4:
                title, seen, expected, errors = stack.pop()
                if name != title or seen != expected or red != errors:
                    return [], []
            else:
                return [], []
            stack[-1][1] += 1
            stack[-1][3] |= red
            if stack[-1][1] != int(result[3]):
                return [], []
        if len(stack) != 1 or stack[0][1] != stack[0][2]:
            return [], []
    elif task["test"].startswith("node --test "):
        if not out.startswith("TAP version ") or re.search(
                r"(?m)^\s*(?:Bail out!|code: 'MODULE_NOT_FOUND'|# cancelled [1-9])", out):
            return [], []
        failed, passed = [], []
        # Node prints suite status as well as each leaf. Only leaves count as tests.
        blocks = re.split(r"(?m)(?=^[ ]*(?:not )?ok \d+ - )", out)
        for block in blocks[1:]:
            match = re.match(r" *(not )?ok \d+ - (.+)", block)
            if not match or re.search(r"(?m)^\s+type: 'suite'$", block):
                continue
            if re.search(r" # (?:SKIP|TODO)\b", match[2], re.I):
                continue
            if match[1] and "code: 'ERR_TEST_FAILURE'" in block:
                return [], []
            (failed if match[1] else passed).append(match[2])
        if not (re.search(rf"^# fail {len(failed)}$", out, re.M)
                and re.search(rf"^# pass {len(passed)}$", out, re.M)):
            return [], []
    else:
        return [], []
    names = failed + passed
    if (bool(code) != bool(failed) or not all(isinstance(n, str) and n for n in names)
            or len(failed) != len(set(failed)) or set(failed).intersection(passed)):
        return [], []
    return sorted(failed), sorted(passed)


def named_failures(task, code, out):
    if task.get("suite_report"):
        return task["suite_report"](code, out)[0]
    if uses_unittest(task):
        return unittest_cases(code, out)[0]
    if task.get("language") == "javascript":
        return javascript_cases(task, code, out)[0]
    if task.get("language") != "go":
        return failure_names(code, out)
    if code != 1 or "[build failed]" in out or "setup failed" in out:
        return []
    return sorted(set(re.findall(r"^\s*--- FAIL: (\S+)", out, re.M)))


def named_passes(task, code, out):
    if task.get("suite_report"):
        return task["suite_report"](code, out)[1]
    if uses_unittest(task):
        return unittest_cases(code, out)[1]
    if task.get("language") == "javascript":
        return javascript_cases(task, code, out)[1]
    if task.get("language") == "go":
        return sorted(set(re.findall(r"^\s*--- PASS: (\S+)", out, re.M)))
    return []


def verified(task, code, out):
    if code != 0:
        return False
    if not task.get("suite_report") and task.get("language") not in ("go", "javascript") and not uses_unittest(task):
        return True
    expected = Counter(task.get("baseline", []))
    required = expected + Counter(task.get("passing", []))
    return bool(expected) and not (required - Counter(named_passes(task, code, out)))


def failure_summary(names):
    """Summarize only the prompt. Verification retains the complete case list."""
    if len(names) <= 24 and len(json.dumps(names)) <= 4000:
        return names
    groups = {}
    for name in names:
        parent = name.split("/", 1)[0].split("[", 1)[0]
        groups.setdefault(parent, []).append(name)
    samples = []
    for parent, cases in sorted(groups.items(), key=lambda pair: -len(pair[1]))[:20]:
        examples = [case for case in cases if case != parent]
        samples.append({"test": parent, "count": len(cases),
                        "examples": list(dict.fromkeys(examples[:2] + examples[-1:]))})
    return {"total": len(names), "groups": len(groups), "sample": samples}


def go_diagnostics(output):
    """Keep representative assertion details, including expected and actual values."""
    lines = output.splitlines()
    sites, failures = {}, []
    for i, line in enumerate(lines):
        match = re.match(r"\s*(?:--- FAIL: )(\S+)", line)
        if match:
            failures.append(match[1])
        elif re.match(r"^\s*(?:\S+\.go:\d+:|panic:)", line):
            key = line.strip().split(": ", 1)[0].rstrip(":")
            if key not in sites and len(sites) < 16:
                block = [line.strip()]
                for detail in lines[i+1:i+9]:
                    if not detail.startswith((" ", "\t")) or "--- " in detail:
                        break
                    block.append(detail.strip())
                sites[key] = clip("\n".join(block), 420)
    if failures:
        sites["cases"] = json.dumps(failure_summary(failures))
    return clip("\n".join(sites.values()), 4500)


def regression_feedback(task, diff, output):
    failures = named_failures(task, 1, output)
    regressions = sorted(set(failures).intersection(task["passing"]))
    if not regressions:
        return {}
    return dict(rejected_diff=clip(diff, 5000), regressions=regressions,
                diagnostics=go_diagnostics(output) if task["language"] == "go" else clip(output),
                previously_fixed=sorted(set(task["baseline"]).intersection(named_passes(task, 1, output))))
