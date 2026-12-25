"""Evidence selection: rank by failure output, test imports, keywords.

Large files are sent as line windows around matches, not the first
12,000 characters (the buggy lines are rarely at the top).
"""

import ast
import re

STOP = {"the", "a", "an", "is", "in", "on", "of", "to", "and", "or",
        "when", "with", "for", "it", "this", "that", "not", "are",
        "test", "tests", "error", "failed", "assert"}


def _keywords(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-zA-Z_][a-zA-Z0-9_]{2,}", (text or "").lower())
            if w not in STOP}


def _traceback_paths(failure_output: str) -> set[str]:
    paths = set()
    for m in re.finditer(r'File "([^"]+)"|([\w./-]+\.(?:py|js|ts|go)):\d+', failure_output or ""):
        raw = m.group(1) or m.group(2) or ""
        paths.add(raw.replace("\\", "/").lower())
    return paths


def _imported_modules(files: dict[str, str]) -> set[str]:
    mods = set()
    for path, content in files.items():
        if "test" not in path.lower():
            continue
        for m in re.finditer(r"(?:from|import|require\(|from\s+['\"])\s*['\"]?([\w./@-]+)", content):
            mod = m.group(1).strip("./").replace("/", ".").lower()
            mods.update(part for part in mod.split(".") if len(part) > 2)
    return mods


def _windows(content: str, words: set[str], budget: int,
             symbols: set[str], anchors: set[int]) -> str:
    lines = content.splitlines()
    matches = []
    for i, line in enumerate(lines):
        tokens = set(re.findall(r"[A-Za-z_]\w*", line))
        score = 100 * (i in anchors) + 6 * len(tokens & symbols)
        score += len({token.lower() for token in tokens} & words)
        if score:
            matches.append((i not in anchors, -score, i))
    ranked = sorted(matches) or [(True, 0, 0)]
    used = 0
    excerpts = []
    for _, _, i in ranked:
        if any(lo <= i < hi for lo, hi, _ in excerpts):
            continue
        lo, hi = max(0, i - 8), min(len(lines), i + 13)
        while lo < hi:
            header = f"[Lines {lo + 1}-{hi}]\n"
            excerpt = header + "\n".join(lines[lo:hi]) + "\n"
            if used + len(excerpt) <= budget and not any(
                lo < stop and hi > start for start, stop, _ in excerpts
            ):
                excerpts.append((lo, hi, excerpt))
                used += len(excerpt)
                break
            if i - lo >= hi - i - 1 and lo < i:
                lo += 1
            elif hi > i + 1:
                hi -= 1
            else:
                break
        if budget - used < 100 or len(excerpts) == 8:
            break
    return "".join(excerpt for _, _, excerpt in sorted(excerpts))


def _failing_python_test_context(files: dict[str, str], output: str) -> tuple[str, list[tuple[str, int]]]:
    """Use the reported test node rather than unrelated tests for symbol ranking."""
    nodes: dict[str, set[str]] = {}
    for path, name in re.findall(
        r"(?m)^\s*(?:FAILED|SUBFAILED[^\r\n]*?)\s+([^\s:]+\.py)::(?:\w+::)*(\w+)", output
    ):
        nodes.setdefault(path, set()).add(name)
    pieces, anchors = [], []
    for path, names in nodes.items():
        if path not in files:
            continue
        text = files[path]
        lines = text.splitlines()
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        tests = [node for node in ast.walk(tree)
                 if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names]
        if not tests:
            continue
        pieces.extend(lines[node.lineno - 1] for node in tree.body
                      if isinstance(node, (ast.Import, ast.ImportFrom)))
        for node in tests:
            anchors.append((path.lower(), node.lineno - 1))
            pieces.extend(lines[node.lineno - 1:node.end_lineno])
    return "\n".join(pieces), anchors


def select_evidence(files: dict[str, str], description: str,
                    budget_chars: int = 48000, per_file_chars: int = 12000,
                    max_files: int = 15, failure_output: str = "",
                    *, preferred_paths: tuple[str, ...] = ()) -> dict[str, str]:
    words = _keywords(description) | _keywords(failure_output)
    tb_paths = _traceback_paths(failure_output)
    imported = _imported_modules(files)
    locations = [
        ((python_path or other_path).replace("\\", "/").lower(),
         int(python_line or other_line) - 1)
        for python_path, python_line, other_path, other_line in re.findall(
            r'File "([^"]+)", line (\d+)|([\w./-]+\.(?:py|js|ts|go)):(\d+)',
            failure_output or "",
        )
    ]
    # Symbols the tests exercise: definitions of these in source files
    # are prime suspects even when the title shares no words.
    focused, test_anchors = _failing_python_test_context(files, failure_output)
    locations.extend(test_anchors)
    test_text = focused or "\\n".join(c for pth, c in files.items() if "test" in pth.lower())
    test_symbols = {w for w in re.findall(r"[A-Za-z_][A-Za-z0-9_]{3,}", test_text)}

    def score(item):
        path, content = item
        low = path.lower()
        stem = re.sub(r"\.[^.]+$", "", low.rsplit("/", 1)[-1])
        s = 0
        if any(low.endswith(tp) or tp.endswith(low) for tp in tb_paths):
            s += 100
        if stem in imported:
            s += 40
        s += sum(3 for w in words if w in low)
        lower = content.lower()
        s += sum(1 for w in words if w in lower)
        if "test" not in low:
            defined = set(re.findall(r"(?:def|class|func|function)\s+\(?[\w*]*\)?\s*([A-Za-z_][A-Za-z0-9_]*)", content))
            s += 10 * len(defined & test_symbols)
            if stem and stem in test_text.lower():
                s += 25
        if "test" in low:
            s += 2
        return (-s, path)

    priorities = {path: index for index, path in enumerate(preferred_paths)}
    ranked = sorted(
        files.items(),
        key=lambda item: (priorities.get(item[0], len(priorities)), *score(item)),
    )[:max_files]
    evidence, used = {}, 0
    for path, content in ranked:
        if used >= budget_chars:
            break
        allowance = min(per_file_chars, budget_chars - used)
        anchors = {line for target, line in locations
                   if target == path.lower() or target.endswith("/" + path.lower())}
        piece = content if len(content) <= allowance else _windows(
            content, words, allowance, test_symbols, anchors
        )
        if not piece:
            continue
        evidence[path] = piece
        used += len(piece)
    return evidence



def select_retry_evidence(files: dict[str, str], description: str,
                          budget_chars: int, *, failure_output: str,
                          attempted_paths=(), diagnosis_paths=(), test_paths=()) -> dict[str, str]:
    """Prioritize the attempted source and failing tests in a bounded retry prompt."""
    def existing(paths, limit):
        output = []
        for path in paths:
            if not isinstance(path, str):
                continue
            normalized = path.replace("\\", "/").casefold().removeprefix("./")
            candidates = [key for key in files
                          if normalized == key.casefold() or normalized.endswith("/" + key.casefold())]
            if len(candidates) == 1 and candidates[0] not in output:
                output.append(candidates[0])
            if len(output) == limit:
                break
        return output

    failed = re.findall(
        r"^(?:FAILED[ \t]+|SUBFAILED\([^\r\n]*\)[ \t]*(?:\r?\n)?[ \t]*)([^:\r\n]+)::",
        failure_output, re.MULTILINE,
    )
    traced = existing(sorted(_traceback_paths(failure_output)), 2)
    tests = existing((*failed, *test_paths), 2)
    attempted = existing(attempted_paths, 2)
    diagnosed = existing(diagnosis_paths, 2)
    preferred = tuple(dict.fromkeys([*attempted, *tests, *diagnosed, *traced]))
    total = min(budget_chars, 18000)
    per_file = min(4500, max(1, total // max(1, min(len(preferred), 4))))
    return select_evidence(files, description, total, per_file, max_files=8,
                           failure_output=failure_output, preferred_paths=preferred)
