"""Exact search/replace edits: the model never writes unified diffs.

Each edit must match exactly once. Git produces the diff afterwards,
so a malformed hunk can never reach `git apply`.
"""

import ast
import difflib
import json
import re
from pathlib import Path

from bugbot.core.errors import PatchError

BLOCKED_PARTS = {".git", ".github", "node_modules", ".venv"}
BLOCKED_NAMES = {".env", "credentials", "id_rsa", "id_ed25519"}
BLOCKED_SUFFIXES = {".pem", ".key", ".p12", ".pfx"}
TEST_PARTS = {"tests", "test", "__tests__", "spec"}


def _is_secret_path(rel: Path) -> bool:
    name = rel.name.lower()
    return (
        name in BLOCKED_NAMES
        or name.startswith(".env.")
        or name.startswith("credentials.")
        or rel.suffix.lower() in BLOCKED_SUFFIXES
    )


def _is_test_path(rel: Path) -> bool:
    name = rel.name.lower()
    return (
        bool(TEST_PARTS & {part.lower() for part in rel.parts[:-1]})
        or name.startswith("test_")
        or name.endswith(("_test.py", "_test.go", ".test.js", ".test.ts",
                          ".spec.js", ".spec.ts"))
        or name == "conftest.py"
    )



def _loose_blocks(text):
    """Accept marker variants models actually emit (Helium bench 2026-12-26:
    parse/cachetools died on format, not fix quality)."""
    edits = []
    # FILE: path + fenced old/new pair, or Old:/New: labels with fences
    for m in re.finditer(
        r"(?ms)(?:FILE:\s*|File:\s*|`)([\w./-]+\.\w+)`?\s*\n"
        r"(?:```\w*\n(.*?)\n```|(?:Old|Search|Before):?\s*\n```\w*\n(.*?)\n```)"
        r"\s*(?:```\w*\n(.*?)\n```|(?:New|Replace|After):?\s*\n```\w*\n(.*?)\n```)",
        text):
        path = m.group(1)
        old = m.group(2) if m.group(2) is not None else m.group(3)
        new = m.group(4) if m.group(4) is not None else m.group(5)
        if old:
            edits.append({"path": path, "old": old, "new": new or ""})
    if edits:
        return edits
    # SEARCH/REPLACE markers without FILE line handled by caller w/ diagnosis path
    for m in re.finditer(r"(?ms)<<<<<<<+\s*SEARCH\s*\n(.*?)\n=======+\s*\n(.*?)\n>>>>>>>+\s*REPLACE", text):
        edits.append({"path": "", "old": m.group(1), "new": m.group(2)})
    return edits

def parse_edits(content: str, default_path: str = "") -> list[dict]:
    """Tolerant edit parsing: models wrap JSON in fences/prose and
    use variant key names (bench runs 3-4, py-parse)."""
    text = (content or "").strip()
    blocks = re.findall(
        r"(?m)^(?:FILE:\s*)?(\S+\.\w+)\s*\n<<<<<<< SEARCH\n(.*?)\n=======\n(.*?)\n>>>>>>> REPLACE",
        text, flags=re.S)
    if blocks:
        return [{"path": a, "old": b, "new": c} for a, b, c in blocks]
    loose = _loose_blocks(text)
    if loose:
        for e in loose:
            e["path"] = e["path"] or default_path
        if all(e["path"] for e in loose):
            return loose
    # Unified-diff fallback: convert hunks to search/replace.
    diff_edits = []
    for m in re.finditer(r"(?m)^\+\+\+ b/(\S+)\n((?:@@[^\n]*\n(?:[ +\-][^\n]*\n?)+)+)", text):
        path, body = m.group(1), m.group(2)
        for hunk in re.split(r"(?m)^@@[^\n]*\n", body)[1:]:
            old_lines, new_lines = [], []
            for ln in hunk.splitlines():
                if ln.startswith("-") and not ln.startswith("---"):
                    old_lines.append(ln[1:])
                elif ln.startswith("+") and not ln.startswith("+++"):
                    new_lines.append(ln[1:])
                elif ln.startswith(" "):
                    old_lines.append(ln[1:]); new_lines.append(ln[1:])
            if old_lines:
                diff_edits.append({"path": path, "old": "\n".join(old_lines), "new": "\n".join(new_lines)})
    if diff_edits:
        return diff_edits
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.M)
    data = None
    for candidate in (text, text[text.find("{"):text.rfind("}") + 1],
                      text[text.find("["):text.rfind("]") + 1]):
        if not candidate:
            continue
        for attempt in (candidate, re.sub(r",\s*([}\]])", r"\1", candidate)):
            try:
                data = json.loads(attempt)
                break
            except ValueError:
                continue
        if data is not None:
            break
    if data is None:
        for candidate in (text, text[text.find("{"):text.rfind("}") + 1],
                          text[text.find("["):text.rfind("]") + 1]):
            try:
                data = ast.literal_eval(candidate)
                break
            except (ValueError, SyntaxError):
                continue
    if data is None:
        raise PatchError("Edits are not valid JSON.")
    if isinstance(data, dict):
        data = data.get("edits") or data.get("patches") or [data]
    if not isinstance(data, list) or not data:
        raise PatchError('Expected {"edits": [{"path","old","new"}, ...]}.')
    edits = []
    for edit in data:
        if not isinstance(edit, dict):
            raise PatchError(f"Invalid edit block: {edit!r}")
        path = edit.get("path") or edit.get("file") or edit.get("filename")
        old = edit.get("old") or edit.get("search") or edit.get("old_text") or edit.get("before")
        new = edit.get("new", edit.get("replace", edit.get("new_text", edit.get("after"))))
        if not (isinstance(path, str) and path and isinstance(old, str) and old
                and isinstance(new, str)):
            raise PatchError(f"Invalid edit block: {edit!r}")
        edits.append({"path": path, "old": old, "new": new})
    return edits



def _fuzzy_span(text, old):
    """Locate old in text tolerantly: anchor on most-similar line window.
    Models paraphrase/truncate SEARCH text (Helium 2026-12-26: 3/3 died
    on exact match). Accept only a unique window >=0.75 similar."""
    file_lines = text.splitlines()
    old_lines = [ln for ln in old.splitlines() if ln.strip()]
    if len(old_lines) < 2 or not file_lines:
        return None
    n = len(old_lines)
    scored = []
    for size in {n, max(1, n - 1), n + 1}:
        for i in range(len(file_lines) - size + 1):
            window = "\n".join(x.strip() for x in file_lines[i:i + size] if x.strip())
            ratio = difflib.SequenceMatcher(None, window,
                        "\n".join(x.strip() for x in old_lines)).ratio()
            scored.append((ratio, i, i + size))
    scored.sort(reverse=True)
    if not scored or scored[0][0] < 0.85:
        return None
    if len(scored) > 1 and scored[1][0] > scored[0][0] - 0.05 and scored[1][1] != scored[0][1]:
        return None
    return scored[0][1], scored[0][2]

def apply_edits(repository: Path, edits: list[dict],
                allowed_test_paths=()) -> list[str]:
    """Apply edits atomically-ish; return changed paths.

    On any failure, already-written files are restored.
    """
    repository = Path(repository).resolve()
    originals: dict[Path, str] = {}
    changed = []
    try:
        for edit in edits:
            rel = Path(edit["path"])
            if rel.is_absolute() or ".." in rel.parts or BLOCKED_PARTS & set(rel.parts):
                raise PatchError(f"Edit path not allowed: {edit['path']}")
            if _is_secret_path(rel):
                raise PatchError(f"Edit path is a secret file: {edit['path']}")
            if _is_test_path(rel) and edit["path"] not in set(allowed_test_paths):
                raise PatchError(
                    f"Edit modifies an existing test not required by the "
                    f"diagnosis: {edit['path']}"
                )
            target = (repository / rel).resolve()
            if repository not in target.parents or not target.is_file():
                raise PatchError(f"Edit target does not exist: {edit['path']}")
            text = target.read_text(encoding="utf-8")
            count = text.count(edit["old"])
            if count == 0:
                # Models often get indentation/trailing space slightly
                # wrong (bench run 2, py-tenacity). Fall back to a
                # unique whitespace-normalised line match.
                file_lines = text.splitlines(keepends=True)
                old_lines = [ln.strip() for ln in edit["old"].splitlines() if ln.strip()]
                hits = []
                if old_lines:
                    stripped = [ln.strip() for ln in file_lines]
                    for i in range(len(stripped) - len(old_lines) + 1):
                        window = [x for x in stripped[i:i + len(old_lines) + 4] if x]
                        if window[:len(old_lines)] == old_lines:
                            # span until enough non-blank lines consumed
                            j, seen = i, 0
                            while j < len(file_lines) and seen < len(old_lines):
                                if stripped[j]:
                                    seen += 1
                                j += 1
                            hits.append((i, j))
                if len(hits) == 1:
                    i, j = hits[0]
                    new_text = "".join(file_lines[:i]) + edit["new"].rstrip("\n") + "\n" + "".join(file_lines[j:])
                    if target.suffix == ".py":
                        try:
                            ast.parse(new_text)
                        except SyntaxError as exc:
                            raise PatchError(f"Edit breaks Python syntax in {edit['path']}: {exc}") from exc
                    originals.setdefault(target, text)
                    target.write_text(new_text, encoding="utf-8")
                    changed.append(edit["path"])
                    continue
                span = _fuzzy_span(text, edit["old"])
                if span is None:
                    raise PatchError(
                        f"Old text not found in {edit['path']}. "
                        "Copy it exactly from the evidence, including indentation."
                    )
                i, j = span
                lines = text.splitlines(keepends=True)
                new_text = "".join(lines[:i]) + edit["new"].rstrip("\n") + "\n" + "".join(lines[j:])
                if target.suffix == ".py":
                    try:
                        ast.parse(new_text)
                    except SyntaxError as exc:
                        raise PatchError(f"Edit breaks Python syntax in {edit['path']}: {exc}") from exc
                originals.setdefault(target, text)
                target.write_text(new_text, encoding="utf-8")
                changed.append(edit["path"])
                continue
            if count > 1:
                raise PatchError(
                    f"Old text matches {count} places in {edit['path']}. "
                    "Include more surrounding lines so it matches exactly once."
                )
            new_text = text.replace(edit["old"], edit["new"], 1)
            if target.suffix == ".py":
                try:
                    ast.parse(new_text)
                except SyntaxError as exc:
                    raise PatchError(f"Edit breaks Python syntax in {edit['path']}: {exc}") from exc
            originals.setdefault(target, text)
            target.write_text(new_text, encoding="utf-8")
            changed.append(edit["path"])
    except PatchError:
        for path, text in originals.items():
            path.write_text(text, encoding="utf-8")
        raise
    return changed
