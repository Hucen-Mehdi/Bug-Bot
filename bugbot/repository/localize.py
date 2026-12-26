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


def seed(tools, output, tests):
    """Expose the same numbered lines as read(), subject to the same edit checks."""
    anchors = locate(tools.files, output, tests)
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
