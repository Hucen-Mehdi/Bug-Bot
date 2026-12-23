"""Exact search/replace edits: the model never writes unified diffs.

Each edit must match exactly once. Git produces the diff afterwards,
so a malformed hunk can never reach `git apply`.
"""

import ast
import json
from pathlib import Path

from bugbot.core.errors import PatchError

BLOCKED_PARTS = {".git", ".github", "node_modules", ".venv"}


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


def apply_edits(repository: Path, edits: list[dict]) -> list[str]:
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
            target = (repository / rel).resolve()
            if repository not in target.parents or not target.is_file():
                raise PatchError(f"Edit target does not exist: {edit['path']}")
            text = target.read_text(encoding="utf-8")
            count = text.count(edit["old"])
            if count == 0:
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
