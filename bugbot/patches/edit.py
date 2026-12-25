"""Exact search/replace edits: the model never writes unified diffs.

Each edit must match exactly once. Git produces the diff afterwards,
so a malformed hunk can never reach `git apply`.
"""

import ast
import json
import keyword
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
    if rel.suffix.lower() in {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx"}:
        stem = rel.stem.lower()
        if (stem == "test" or stem.startswith("test-")
                or stem.endswith((".test", ".spec", "-test", "_test"))):
            return True
    return (
        bool(TEST_PARTS & {part.lower() for part in rel.parts[:-1]})
        or name.startswith("test_")
        or name.endswith(("_test.py", "_test.go", ".test.js", ".test.ts",
                          ".spec.js", ".spec.ts"))
        or name == "conftest.py"
    )


class EditFormatError(PatchError):
    """A model reply did not contain a complete, unambiguous edit set."""

    def __init__(self, code: str, detail: str, *, line: int | None = None,
                 block: int | None = None, path: str | None = None):
        self.code = code
        self.line = line
        self.block = block
        self.path = path if path and re.fullmatch(r"[\w./ -]{1,240}", path) else None
        location = f"Edit {block}" if block is not None else "Edit reply"
        if self.path:
            location += f" for {self.path}"
        if line is not None:
            location += f" at reply line {line}"
        super().__init__(f"{location}: {detail}")


_SEARCH = "<<<<<<< SEARCH"
_DIVIDER = "======="
_REPLACE = ">>>>>>> REPLACE"
_MARKERS = {_SEARCH, _DIVIDER, _REPLACE}
_HEADER = re.compile(r"(?:FILE:[ \t]*)?([^:\r\n]+\.[A-Za-z0-9]+)[ \t]*")


def _parse_blocks(lines: list[str]) -> list[dict]:
    edits = []
    path = None
    header_line = None
    section = None
    search = []
    replacement = []

    def reject(code, detail, line):
        raise EditFormatError(code, detail, block=len(edits) + 1, path=path, line=line)

    for line_number, line in enumerate(lines, 1):
        marker = line.rstrip(" \t")
        if section is None:
            if marker == _SEARCH:
                if not path:
                    reject("missing_file", "Add FILE: relative/path immediately before SEARCH.", line_number)
                section = "search"
            elif marker in _MARKERS:
                reject("unexpected_marker", "Start a new block with FILE and SEARCH.", line_number)
            else:
                if re.match(r"^[ \t]*(?:[\[{]|diff --git |--- a/|\+\+\+ b/|@@ )", line):
                    reject("mixed_formats", "Use a single format for the entire edit set.", line_number)
                header = _HEADER.fullmatch(line.strip())
                next_is_search = line_number < len(lines) and lines[line_number].strip() == _SEARCH
                if line.lstrip().startswith("FILE:") or (header and next_is_search):
                    if path:
                        reject("missing_search", "Incomplete edit. Add <<<<<<< SEARCH after the file header.", line_number)
                    if not header:
                        reject("invalid_file", "Use FILE: relative/path with a file extension.", line_number)
                    path, header_line = header[1].strip(), line_number
            continue

        if marker == _DIVIDER and section == "search":
            if not "\n".join(search).strip():
                reject("empty_search", "SEARCH must contain exact non-empty source text.", line_number)
            section = "replace"
        elif marker == _REPLACE and section == "replace":
            edits.append({"path": path, "old": "\n".join(search), "new": "\n".join(replacement)})
            path = section = None
            search, replacement = [], []
        elif marker in _MARKERS:
            expected = _DIVIDER if section == "search" else _REPLACE
            reject("unexpected_marker", f"Incomplete edit. Expected {expected} before this marker.", line_number)
        else:
            (search if section == "search" else replacement).append(line)

    if path:
        expected = {None: _SEARCH, "search": _DIVIDER, "replace": _REPLACE}[section]
        reject("incomplete_block", f"Incomplete edit. Missing {expected}. Resend the full edit set.", header_line)
    return edits


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result and json.dumps(result[key], sort_keys=True) != json.dumps(value, sort_keys=True):
            raise EditFormatError("duplicate_key", "JSON repeats a key with conflicting values. Use each field once.")
        result[key] = value
    return result


def _one_field(edit, names, path, block):
    values = [edit[name] for name in names if name in edit]
    if len(values) > 1 and any(value != values[0] for value in values[1:]):
        raise EditFormatError("conflicting_fields", f"Conflicting values for {names[0]}.",
                              path=path, block=block)
    return values[0] if values else None


def parse_edits(content: str) -> list[dict]:
    """Parse one complete edit set, tolerating prose, fences and CRLF."""
    text = (content or "").replace("\r\n", "\n").strip()
    lines = text.split("\n")
    if any(line.rstrip(" \t") in _MARKERS or line.lstrip().startswith("FILE:") for line in lines):
        return _parse_blocks(lines)
    if re.search(r"^(?:diff --git |--- a/|\+\+\+ b/|@@ )", text, re.M):
        return _parse_diff(text)
    start = re.search(r"[\[{]", text)
    if start is None:
        raise EditFormatError("missing_edits", "Return complete FILE blocks or a JSON edits array.")
    # Strip trailing commas outside quoted strings only.
    candidate = re.sub(r'"(?:\\.|[^"\\])*"|,(?=\s*[}\]])',
                       lambda match: match[0] if match[0].startswith('"') else "",
                       text[start.start():])
    try:
        data, end = json.JSONDecoder(object_pairs_hook=_unique_keys).raw_decode(candidate)
    except json.JSONDecodeError as exc:
        line = text.count("\n", 0, start.start()) + exc.lineno
        raise EditFormatError("invalid_json", f"Invalid JSON at column {exc.colno}. "
                              "Resend the entire edits array with quoted strings and closing brackets.",
                              line=line) from exc
    if re.search(r"[\[\]{}]", candidate[end:]):
        raise EditFormatError("extra_json", "Return exactly one JSON edit set.")
    if isinstance(data, dict):
        if "edits" in data and "patches" in data:
            raise EditFormatError("conflicting_fields", "Use one edits array.")
        data = data.get("edits", data.get("patches", [data]))
    if not isinstance(data, list) or not data:
        raise EditFormatError("missing_edits", "Expected a non-empty edits array.")
    edits = []
    for block, edit in enumerate(data, 1):
        if not isinstance(edit, dict):
            raise EditFormatError("invalid_edit", "Each edit must be an object.", block=block)
        path = _one_field(edit, ("path", "file", "filename"), None, block)
        if not isinstance(path, str) or not path.strip():
            raise EditFormatError("invalid_file", "Provide a non-empty relative path.", block=block)
        old = _one_field(edit, ("old", "search", "old_text", "before"), path, block)
        new = _one_field(edit, ("new", "replace", "new_text", "after"), path, block)
        if not isinstance(old, str) or not old.strip():
            raise EditFormatError("empty_search", "Provide exact non-empty text in old.",
                                  path=path, block=block)
        if not isinstance(new, str):
            raise EditFormatError("missing_replace", "Provide a string in new. Use an empty string to delete.",
                                  path=path, block=block)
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


class EditTargetError(PatchError):
    def __init__(self, path: str, detail: str, *, candidates=()):
        self.path = path
        self.candidates = tuple(candidates)
        hint = f" Candidate source paths: {', '.join(self.candidates)}." if candidates else ""
        super().__init__(detail + hint)


def _similar_paths(raw, allowed):
    name = PurePosixPath(raw).name.casefold()
    return sorted(path for path in allowed or () if PurePosixPath(path).name.casefold() == name)[:5]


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
            raise EditTargetError(raw, f"Edit target is outside the allowed source files: {raw}.",
                                  candidates=_similar_paths(raw, allowed))
        entry = repository.joinpath(*rel.parts)
        if any(p.is_symlink() for p in (entry, *entry.parents) if p != repository and repository in p.parents):
            raise PatchError(f"Edit target uses a symbolic link: {raw}")
        target = entry.resolve()
        if repository not in target.parents or not target.is_file():
            raise EditTargetError(raw, f"Edit target does not exist: {raw}.",
                                  candidates=_similar_paths(raw, allowed))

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
    anchor = _best_source_anchor(trimmed, query, anchors) if anchors else _hint_line(lines, old)
    hint = ""
    if anchor is not None:
        start = max(0, anchor - 2)
        excerpt = []
        remaining = 1100
        for line in lines[start:anchor + min(20, max(6, len(query) + 2))]:
            if len(line) + 1 > remaining:
                break
            excerpt.append(line)
            remaining -= len(line) + 1
        if excerpt:
            snippet = "\n".join(excerpt)
            hint = (f"\nNearby source, lines {start + 1}-{start + len(excerpt)}:\n{snippet}"
                    "\nUse the smallest unique SEARCH span copied from these current lines.")
    raise EditTargetError(path, f"Old text not found in {path}. Copy the current source exactly.{hint}")


def _best_source_anchor(lines: list[str], query: list[str], anchors: list[int]) -> int | None:
    """Rank exact first-line anchors for diagnostics only."""
    ranked = sorted(
        ((sum(actual == expected for actual, expected in zip(lines[i:i + len(query)], query)), i)
         for i in anchors),
        reverse=True,
    )
    if len(ranked) > 1 and ranked[0][0] == ranked[1][0]:
        return None
    return ranked[0][1]


def _hint_line(lines: list[str], search: str) -> int | None:
    """Choose relevant current source for feedback without guessing an edit."""
    tokens = {word for word in re.findall(r"[A-Za-z_]\w{2,}", search)
              if not keyword.iskeyword(word) and word not in {"self", "this", "const", "let", "var"}}
    best = None
    best_score = 0
    for index, line in enumerate(lines):
        matches = tokens.intersection(re.findall(r"[A-Za-z_]\w{2,}", line))
        if len(matches) < 2 and not any(len(word) >= 6 for word in matches):
            continue
        score = sum(min(len(word), 12) for word in matches)
        if score > best_score:
            best, best_score = index, score
    return best
