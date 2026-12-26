"""Bounded, reproducible source locations from failures and the tests that call them."""

import ast
import re
from pathlib import Path

from bugbot.patches.edit import _is_test_path

FRAME = re.compile(r"""([\w./-]+\.(?:py|go|[cm]?[jt]sx?))(?::|["'], line )(\d+)""")
CALL = re.compile(r"\b([A-Za-z_$][\w$]{1,80})\s*\(")
DECL = re.compile(
    r"^\s*(?:export\s+)?(?:async\s+)?(?:function|class|const|let|var|func)"
    r"\s+(?:\([^)]*\)\s*)?([\w$]+)"
)


def definitions(path, source):
    if path.endswith(".py"):
        try:
            nodes = ast.walk(ast.parse(source))
            return [
                (n.name, n.lineno)
                for n in nodes
                if isinstance(n, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            ]
        except (ValueError, SyntaxError, RecursionError):
            return []
    return [
        (hit[1], n) for n, line in enumerate(source.splitlines(), 1) if (hit := DECL.match(line))
    ]


def locate(files, output, tests):
    """Return scored path/line anchors, without using a reference patch."""
    frames = {}
    symbols = set(CALL.findall(output))
    for raw, number in FRAME.findall(output.replace("\\", "/")):
        if len(number) > 7:
            continue
        matches = [p for p in files if raw == p or raw.endswith("/" + p)]
        if matches:
            path = max(matches, key=len)
            frames[path] = int(number)
    sources = {}
    for path, source in files.items():
        if not _is_test_path(Path(path)):
            sources[path] = source
            continue
        lines = source.splitlines()
        hits = [frames[path]] if path in frames else []
        for test in tests:
            name = test.split("::")[-1].split("[")[0]
            if name:
                hits.extend(i for i, line in enumerate(lines, 1) if name in line)
        for line in hits[:5]:
            symbols.update(CALL.findall("\n".join(lines[max(0, line - 5) : line + 12])))
    anchors = []
    for path, source in sources.items():
        if path in frames:
            anchors.append((0, path, frames[path], "failure frame"))
        for name, line in definitions(path, source):
            if name in symbols:
                anchors.append((1, path, line, "called symbol " + name))
    return sorted(anchors)


def suspects(files, output, runtime):
    """Rank executed lines by Ochiai suspiciousness, then exception and exit evidence.

    Neighboring green tests are controls, not proof of causation. Use at most one
    candidate per function to avoid spending every excerpt on the same stack frame.
    """
    if not runtime or runtime.get("status") != "ok":
        return []
    if "suite" in runtime:
        locations = []
        for raw, ticks in runtime["suite"].items():
            matches = [
                p
                for p in files
                if (raw == p or raw.endswith("/" + p)) and not _is_test_path(Path(p))
            ]
            if not matches:
                continue
            path = max(matches, key=len)
            for n in ticks or [1]:
                if 1 <= n <= len(files[path].splitlines()):
                    locations.append(
                        (
                            0,
                            path,
                            n,
                            "suite coverage: executed block"
                            if ticks
                            else "suite coverage: loaded file, line unknown",
                        )
                    )
                    break
        return locations
    failures, controls = runtime["failures"], runtime["controls"]
    best = {}
    lines = {}
    for path, line, start, failed, passed, tick, error, returned in runtime["rows"]:
        if path not in files or _is_test_path(Path(path)):
            continue
        if path not in lines:
            lines[path] = files[path].splitlines()
        if not 1 <= line <= len(lines[path]):
            continue
        code = lines[path][line - 1].strip()
        if not code or code.startswith("#"):
            continue
        score = failed / (failures * (failed + passed)) ** 0.5
        if error and error in output and error not in {"StopIteration", "GeneratorExit"}:
            score += 0.35
            clue = "raised " + error
        elif re.match(r"(?:if|elif|while|assert|raise)\b", code):
            score += 0.12
            clue = "decision"
        elif returned:
            score += 0.08
            clue = "function exit"
        else:
            clue = "execution"
        key = (path, start)
        rank = (score, tick)
        if key not in best or rank > best[key][0]:
            evidence = f"runtime {clue}, hit by {failed}/{failures} failing"
            evidence += f" and {passed}/{controls} passing tests" if controls else ", no controls"
            best[key] = (rank, path, line, evidence)
    return sorted(best.values(), reverse=True)


def seed(tools, output, tests, runtime=None):
    """Expose the same numbered lines as read(), subject to the same edit checks."""
    anchors = locate(tools.files, output, tests)
    ranked = suspects(tools.files, output, runtime)
    if ranked:
        # Protect the innermost direct traceback location. Static symbol guesses
        # remain available when no trustworthy runtime evidence exists.
        frames = [a for a in anchors if a[0] == 0]
        if "suite" in runtime:
            paths = {a[1] for a in ranked}
            anchors = frames + [a for a in anchors if a[1] in paths] + ranked + anchors
        else:
            anchors = frames[:1] + ranked + anchors
        tools.history.append(
            "Trace hits suggest hypotheses only. Suite coverage is aggregate. Check causality "
            "before editing."
        )
    excerpts = []
    used = 0
    for _, path, line, why in anchors:
        if not 1 <= line <= len(tools.files[path].splitlines()) or (path, line) in tools.seen:
            continue
        start = max(1, line - 5)
        excerpt = tools.read({"path": path, "start": start, "end": line + 12})
        tools.history.append(why + "\n" + excerpt)
        excerpts.append({"path": path, "line": line, "evidence": why})
        used += len(excerpt)
        if len(excerpts) == 3 or used >= tools.limit // 4:
            break
    return excerpts
