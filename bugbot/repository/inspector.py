"""Safe, bounded repository file inspection."""

from dataclasses import dataclass
from pathlib import Path

IGNORED_DIRS = {
    ".git", ".venv", "venv", "node_modules", "__pycache__",
    ".next", "dist", "build", "target", ".tox",
}

ALLOWED_EXTENSIONS = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs",
    ".rs", ".go", ".toml", ".json", ".md", ".yaml", ".yml",
}


@dataclass(frozen=True, slots=True)
class RepositoryFile:
    path: str
    size: int


def inspect_repository(
    root: Path,
    max_files: int = 500,
    max_file_bytes: int = 2_000_000,
) -> list[RepositoryFile]:
    root = Path(root).resolve()

    if not root.is_dir():
        raise ValueError(f"Not a directory: {root}")
    if max_files < 1 or max_file_bytes < 1:
        raise ValueError("Inspection limits must be positive.")

    candidates = []

    for path in root.rglob("*"):
        if any(part in IGNORED_DIRS for part in path.relative_to(root).parts):
            continue
        if path.is_symlink() or not path.is_file():
            continue
        if path.suffix.lower() not in ALLOWED_EXTENSIONS:
            continue
        if ".min." in path.name.lower():
            continue

        try:
            size = path.stat().st_size
        except OSError:
            continue

        if size <= max_file_bytes:
            candidates.append(path)

    def priority(path: Path) -> tuple[int, str]:
        name = path.name.lower()
        relative = path.relative_to(root).as_posix().lower()

        if name.startswith(("test_",)) or "/tests/" in f"/{relative}/":
            rank = 0
        elif name in {"pyproject.toml", "package.json", "cargo.toml"}:
            rank = 1
        elif path.suffix.lower() in {".py", ".ts", ".tsx", ".js", ".jsx", ".rs"}:
            rank = 2
        else:
            rank = 3

        return rank, relative

    candidates.sort(key=priority)

    return [
        RepositoryFile(
            path=path.relative_to(root).as_posix(),
            size=path.stat().st_size,
        )
        for path in candidates[:max_files]
    ]
