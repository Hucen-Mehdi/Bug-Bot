"""Evidence selection: rank by failure output, test imports, keywords.

Large files are sent as line windows around matches, not the first
12,000 characters (the buggy lines are rarely at the top).
"""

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


def _windows(content: str, words: set[str], budget: int, context: int = 40) -> str:
    lines = content.splitlines()
    hits = [i for i, ln in enumerate(lines)
            if any(w in ln.lower() for w in words)]
    if not hits:
        return content[:budget]
    spans = []
    for i in hits:
        lo, hi = max(0, i - context), min(len(lines), i + context + 1)
        if spans and lo <= spans[-1][1]:
            spans[-1] = (spans[-1][0], max(spans[-1][1], hi))
        else:
            spans.append((lo, hi))
    out, used = [], 0
    for lo, hi in spans:
        piece = f"# lines {lo + 1}-{hi}\n" + "\n".join(lines[lo:hi]) + "\n"
        if used + len(piece) > budget and out:
            break
        out.append(piece[:budget - used])
        used += len(piece)
        if used >= budget:
            break
    return "\n".join(out)


def select_evidence(files: dict[str, str], description: str,
                    budget_chars: int = 48000, per_file_chars: int = 12000,
                    max_files: int = 15, failure_output: str = "") -> dict[str, str]:
    words = _keywords(description) | _keywords(failure_output)
    tb_paths = _traceback_paths(failure_output)
    imported = _imported_modules(files)
    # Symbols the tests exercise: definitions of these in source files
    # are prime suspects even when the title shares no words.
    test_text = "\n".join(c for pth, c in files.items() if "test" in pth.lower())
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
        s += sum(1 for w in words if w in content.lower())
        if "test" not in low:
            defined = set(re.findall(r"(?:def|class|func|function)\s+\(?[\w*]*\)?\s*([A-Za-z_][A-Za-z0-9_]*)", content))
            s += 10 * len(defined & test_symbols)
            if stem and stem in test_text.lower():
                s += 25
        if "test" in low:
            s += 2
        return (-s, path)

    ranked = sorted(files.items(), key=score)[:max_files]
    evidence, used = {}, 0
    for path, content in ranked:
        if used >= budget_chars:
            break
        allowance = min(per_file_chars, budget_chars - used)
        piece = content if len(content) <= allowance else _windows(content, words, allowance)
        evidence[path] = piece
        used += len(piece)
    return evidence
