"""Repository language detection."""

from pathlib import Path

LANGUAGE_FILES = {
    "python": {".py"},
    "typescript": {".ts", ".tsx"},
    "javascript": {".js", ".jsx", ".mjs", ".cjs"},
    "go": {".go"},
    "rust": {".rs"},
}


def detect_languages(root: Path) -> list[str]:
    root = Path(root)
    found = set()

    for path in root.rglob("*"):
        if not path.is_file():
            continue
        if any(part in {".git", ".venv", "node_modules", "__pycache__"} for part in path.parts):
            continue

        for language, extensions in LANGUAGE_FILES.items():
            if path.suffix.lower() in extensions:
                found.add(language)

    return sorted(found)
