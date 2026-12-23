"""Per-language prepare/test adapters (Step 6).

PREPARE runs with network on, no secrets and no host mounts, and
commits an image. TEST runs offline in the sandbox. Commands are
allowlisted here; repository CI files are hints, never instructions.
"""

import hashlib
from pathlib import Path

ADAPTERS = {
    "python": {
        "image": "python:3.12-slim",
        "detect": ["pyproject.toml", "setup.py", "requirements.txt"],
        "prepare": "pip install -q pytest && (pip install -q -e . 2>/dev/null || true) && (pip install -q -r requirements.txt 2>/dev/null || true)",
        "test": ["sh", "-c", "python3 -m pytest -q -p no:cacheprovider"],
    },
    "javascript": {
        "image": "node:20-slim",
        "detect": ["package.json"],
        "prepare": "npm ci --ignore-scripts 2>/dev/null || npm install --ignore-scripts",
        "test": ["sh", "-c", "npm test --silent"],
    },
    "go": {
        "image": "golang:1.22",
        "detect": ["go.mod"],
        "prepare": "go mod download",
        "test": ["sh", "-c", "GOPROXY=off go test ./..."],
    },
}


def detect_adapter(root: Path) -> str | None:
    root = Path(root)
    for name, spec in ADAPTERS.items():
        if any((root / marker).exists() for marker in spec["detect"]):
            return name
    return None


def image_tag(root: Path, adapter: str) -> str:
    """Cache key from lockfile/manifest contents."""
    digest = hashlib.sha256()
    for marker in ADAPTERS[adapter]["detect"] + ["package-lock.json", "go.sum"]:
        path = Path(root) / marker
        if path.is_file():
            digest.update(path.read_bytes())
    return f"bugbot-prepare-{adapter}:{digest.hexdigest()[:12]}"
