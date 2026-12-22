"""Validation and parsing of unified Git patches."""

import re

from bugbot.core.errors import PatchError

DIFF_HEADER = re.compile(r"^diff --git a/(.+) b/(.+)$")
FORBIDDEN = {"", ".", ".."}


def validate_patch(patch: str) -> list[str]:
    if not isinstance(patch, str) or not patch.strip():
        raise PatchError("Patch is empty.")

    if "\x00" in patch:
        raise PatchError("Patch contains invalid null bytes.")

    lines = patch.splitlines()
    files = []
    current = None

    for line in lines:
        if line.startswith("diff --git "):
            match = DIFF_HEADER.fullmatch(line)
            if not match:
                raise PatchError("Invalid Git diff header.")

            old_path, new_path = match.groups()

            for path in (old_path, new_path):
                parts = path.split("/")
                if (
                    path.startswith("/")
                    or "\\" in path
                    or any(part in FORBIDDEN for part in parts)
                    or ".." in parts
                    or path.startswith(".git/")
                ):
                    raise PatchError("Unsafe patch path.")

            if old_path != new_path:
                raise PatchError("File renames are not supported.")

            current = new_path
            files.append(current)

        elif line.startswith(("--- ", "+++ ")):
            if current is None:
                raise PatchError("File header without diff header.")

    if not files:
        raise PatchError("No valid file changes found.")

    if len(files) != len(set(files)):
        raise PatchError("Duplicate file entries are not supported.")

    return files
