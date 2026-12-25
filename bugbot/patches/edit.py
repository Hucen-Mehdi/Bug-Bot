"""Exact search/replace edits: the model never writes unified diffs.

Each edit must match exactly once. Git produces the diff afterwards,
so a malformed hunk can never reach `git apply`.
"""

import ast
import json
import re
from pathlib import Path, PurePosixPath, PureWindowsPath

from bugbot.core.errors import PatchError

BLOCKED_PARTS = {".git", ".github", "node_modules", ".venv"}
BLOCKED_NAMES = {".env", "credentials", "id_rsa", "id_ed25519"}
BLOCKED_SUFFIXES = {".pem", ".key", ".p12", ".pfx"}
SOURCE_SUFFIXES = {".py", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".go"}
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


def parse_edits(content: str) -> list[dict]:
    """Tolerant edit parsing: models wrap JSON in fences/prose and
    use variant key names (bench runs 3-4, py-parse)."""
    text = (content or "").replace("\r\n", "\n").strip()
    pattern = re.compile(
        r"^(?:FILE:[ \t]*)?([^\n]+\.\w+)[ \t]*\n"
        r"<<<<<<< SEARCH[ \t]*\n(.*?)\n"
        r"=======[ \t]*\n(.*?)\n>>>>>>> REPLACE[ \t]*$",
        re.M | re.S,
    )
    marker = re.compile(r"^(?:<<<<<<< SEARCH|=======|>>>>>>> REPLACE)[ \t]*$", re.M)
    if marker.search(text):
        matches = list(pattern.finditer(text))
        remainder = pattern.sub("", text)
        if not matches or marker.search(remainder) or any(
            len(marker.findall(match[0])) != 3 or not match[2]
            for match in matches
        ):
            raise PatchError("Incomplete or ambiguous SEARCH/REPLACE blocks.")
        return [{"path": m[1].strip(), "old": m[2], "new": m[3]} for m in matches]
    if re.search(r"^(?:diff --git |--- a/|\+\+\+ b/|@@ )", text, re.M):
        return _parse_diff(text)
    start = re.search(r"[\[{]", text)
    if start is None:
        raise PatchError("Edits are not valid JSON.")
    # Strip trailing commas outside quoted strings only.
    candidate = re.sub(r'"(?:\\.|[^"\\])*"|,(?=\s*[}\]])',
                       lambda match: match[0] if match[0].startswith('"') else "",
                       text[start.start():])
    try:
        data, end = json.JSONDecoder().raw_decode(candidate)
    except ValueError as exc:
        raise PatchError("Edits are not valid JSON.") from exc
    if re.search(r"[\[\]{}]", candidate[end:]):
        raise PatchError("Unexpected content after edit JSON.")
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


def _parse_diff(text: str) -> list[dict]:
    """Read complete, context-bearing hunks from existing-file diffs."""
    lines = text.splitlines()
    edits = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.startswith("--- a/"):
            if line.startswith(("+++ ", "@@ ", "--- ")):
                raise PatchError("Unsupported or incomplete diff file header.")
            i += 1
            continue
        path = line[6:]
        i += 1
        if i == len(lines) or lines[i] != f"+++ b/{path}":
            raise PatchError("Diff must edit an existing file without renaming it.")
        i += 1
        first = len(edits)
        while i < len(lines) and lines[i].startswith("@@"):
            match = re.match(r"^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@(?: .*|)$", lines[i])
            if not match:
                raise PatchError("Invalid unified diff hunk header.")
            limits = [int(count) if count is not None else 1 for count in match.groups()]
            old, new = [], []
            i += 1
            while [len(old), len(new)] != limits:
                if i == len(lines) or lines[i][:1] not in {" ", "+", "-"}:
                    raise PatchError("Incomplete unified diff hunk.")
                prefix, content = lines[i][0], lines[i][1:]
                if prefix != "+":
                    old.append(content)
                if prefix != "-":
                    new.append(content)
                if len(old) > limits[0] or len(new) > limits[1]:
                    raise PatchError("Unified diff hunk exceeds its declared size.")
                i += 1
            if not old or old == new:
                raise PatchError("Diff hunk needs a non-empty, changed SEARCH span.")
            edits.append({"path": path, "old": "\n".join(old), "new": "\n".join(new)})
        if first == len(edits):
            raise PatchError("Diff file header has no complete hunk.")
        if i < len(lines) and lines[i][:1] in {"+", "-", " "} and not lines[i].startswith("--- a/"):
            raise PatchError("Unexpected content after unified diff hunk.")
    if not edits:
        raise PatchError("No complete edits in unified diff.")
    return edits


def apply_edits(repository: Path, edits: list[dict], *,
                protected_paths=(), source_paths=None) -> list[str]:
    """Validate the entire edit set before writing and restore bytes on failure."""
    repository = Path(repository).resolve()
    protected = {str(path).replace("\\", "/").casefold() for path in protected_paths}
    allowed = set(source_paths) if source_paths is not None else None
    originals: dict[Path, bytes] = {}
    pending: dict[Path, bytes] = {}
    names: dict[Path, str] = {}

    for edit in edits:
        raw = edit["path"]
        win = PureWindowsPath(raw)
        rel = PurePosixPath(raw)
        if (win.drive or win.root or "\\" in raw or ":" in raw or rel.is_absolute()
                or raw != rel.as_posix() or ".." in rel.parts
                or any(part.lower() in BLOCKED_PARTS or part.endswith((".", " "))
                       for part in rel.parts)):
            raise PatchError(f"Edit path not allowed: {raw}")
        if _is_secret_path(rel) or _is_test_path(rel) or raw.casefold() in protected:
            raise PatchError(f"Edit target is a protected file: {raw}")
        if rel.suffix.lower() not in SOURCE_SUFFIXES or (allowed is not None and raw not in allowed):
            raise PatchError(f"Edit target is outside the allowed source files: {raw}")
        entry = repository.joinpath(*rel.parts)
        if any(p.is_symlink() for p in (entry, *entry.parents) if p != repository and repository in p.parents):
            raise PatchError(f"Edit target uses a symbolic link: {raw}")
        target = entry.resolve()
        if repository not in target.parents or not target.is_file():
            nearby = sorted(p for p in allowed or () if PurePosixPath(p).name == rel.name)
            hint = f" Candidates: {', '.join(nearby[:5])}." if nearby else ""
            raise PatchError(f"Edit target does not exist: {raw}.{hint}")

        try:
            if target not in originals:
                originals[target] = target.read_bytes()
            value = pending.get(target, originals[target])
            bom = value.startswith(b"\xef\xbb\xbf")
            text = value.decode("utf-8-sig")
        except (OSError, UnicodeError) as exc:
            raise PatchError(f"Cannot read source as UTF-8: {raw}") from exc

        old, replacement = (edit[k].replace("\r\n", "\n") for k in ("old", "new"))
        if not old:
            raise PatchError(f"Empty SEARCH text in {raw}.")
        crlf = "\r\n" in text
        if crlf and "\n" in text.replace("\r\n", ""):
            raise PatchError(f"Mixed line endings in {raw}.")
        normalized = text.replace("\r\n", "\n")
        index = normalized.find(old)
        if index >= 0:
            if normalized.find(old, index + 1) >= 0:
                raise PatchError(f"Old text matches multiple places in {raw}. Include more context.")
            end = index + len(old)
        else:
            index, end = _find_line_match(normalized, old, raw)
        updated = normalized[:index] + replacement + normalized[end:]
        if rel.suffix == ".py":
            try:
                ast.parse(updated)
            except SyntaxError as exc:
                raise PatchError(f"Edit breaks Python syntax in {raw} on line {exc.lineno}: {exc.msg}") from exc
        if crlf:
            updated = updated.replace("\n", "\r\n")
        pending[target] = updated.encode("utf-8-sig" if bom else "utf-8")
        names[target] = raw

    changed = [path for path, data in pending.items() if data != originals[path]]
    if not changed:
        raise PatchError("Edits do not change source.")
    written = []
    try:
        for path in changed:
            written.append(path)
            path.write_bytes(pending[path])
    except BaseException:
        failures = []
        for path in reversed(written):
            try:
                path.write_bytes(originals[path])
            except OSError:
                failures.append(names[path])
        if failures:
            raise PatchError(f"Could not restore: {', '.join(failures)}")
        raise
    return [names[path] for path in changed]


def _find_line_match(text: str, old: str, path: str) -> tuple[int, int]:
    """Allow trailing horizontal whitespace drift on complete lines."""
    lines = text.split("\n")
    query = [line.rstrip(" \t") for line in old.split("\n")]
    trimmed = [line.rstrip(" \t") for line in lines]
    hits = []
    anchors = []
    offset = 0
    for i, line in enumerate(lines):
        if trimmed[i] == query[0]:
            anchors.append(i)
            if trimmed[i:i + len(query)] == query:
                hits.append((offset, offset + sum(len(v) for v in lines[i:i + len(query)]) + len(query) - 1))
        offset += len(line) + 1
    if len(hits) == 1:
        return hits[0]
    if hits:
        raise PatchError(f"Old text matches multiple places in {path}. Include more context.")
    hint = ""
    if anchors:
        start = max(0, anchors[0] - 1)
        stop = min(len(lines), start + 5)
        snippet = "\n".join(lines[start:stop])[:500]
        hint = f"\nNearby source, lines {start + 1}-{stop}:\n{snippet}"
    raise PatchError(f"Old text not found in {path}. Copy the current source exactly.{hint}")
