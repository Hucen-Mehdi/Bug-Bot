"""Exact search/replace edits: the model never writes unified diffs.

Each edit must match exactly once. Git produces the diff afterwards,
so a malformed hunk can never reach `git apply`.
"""

import ast
import json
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


def parse_edits(content: str) -> list[dict]:
    try:
        data = json.loads(content)
    except ValueError as exc:
        raise PatchError(f"Edits are not valid JSON: {exc}") from exc
    if isinstance(data, dict):
        data = data.get("edits")
    if not isinstance(data, list) or not data:
        raise PatchError('Expected {"edits": [{"path","old","new"}, ...]}.')
    for edit in data:
        if not isinstance(edit, dict) or not all(
            isinstance(edit.get(k), str) and edit[k] for k in ("path", "old")
        ) or not isinstance(edit.get("new"), str):
            raise PatchError(f"Invalid edit block: {edit!r}")
    return data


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
                raise PatchError(
                    f"Old text not found in {edit['path']}. "
                    "Copy it exactly from the evidence, including indentation."
                )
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
