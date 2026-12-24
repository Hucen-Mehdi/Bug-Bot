"""GitHub repository cloning and workspace management."""

import re
import os,re,subprocess
from pathlib import Path
from urllib.parse import urlparse

from bugbot.core.errors import RepositoryError


def clone_repository(
    repo_url: str,
    workspace_root: Path,
    timeout: int = 120,
    parent_commit: str | None = None,
    fix_commit: str | None = None,
    test_files: list[str] | None = None,
) -> Path:
    parsed = urlparse(repo_url)
    if os.getenv("BUGBOT_MODEL_PROVIDER")=="fake" and Path(repo_url).is_dir():
        parsed = urlparse("https://github.com/local/"+Path(repo_url).name)

    if (
        parsed.scheme != "https"
        or parsed.hostname != "github.com"
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise RepositoryError("Only public HTTPS GitHub repositories are supported.")

    parts = parsed.path.strip("/").removesuffix(".git").split("/")
    if len(parts) != 2 or not all(parts):
        raise RepositoryError("Invalid GitHub repository URL.")

    name = re.sub(r"[^a-zA-Z0-9_.-]", "-", parts[1])
    if name in {".", ".."}:
        raise RepositoryError("Invalid repository name.")

    root = Path(workspace_root).expanduser().resolve()
    destination = root / name

    try:
        root.mkdir(parents=True, exist_ok=True)

        if destination.exists() or destination.is_symlink():
            raise RepositoryError(
                f"Destination already exists: {destination}"
            )

        clone_cmd = ["git", "clone", "-q", "-c", "core.autocrlf=false"]
        if parent_commit:
            # Partial clone: history without blobs until checkout needs them.
            clone_cmd += ["--filter=blob:none"]
        else:
            clone_cmd += ["--depth", "1"]
        clone_cmd += ["--", repo_url, str(destination)]
        subprocess.run(clone_cmd, check=True, capture_output=True,
                       text=True, timeout=max(timeout, 600))
        if parent_commit:
            # Benchmark snapshot: parent code + the fix commit's tests.
            # The model never sees the fix itself.
            for cmd in (["git", "checkout", "-q", parent_commit],
                        ["git", "checkout", "-q", fix_commit, "--",
                         *(test_files or [])],
                        ["git", "reset", "-q"]):
                if cmd[-1] == "--":
                    continue
                subprocess.run(cmd, cwd=destination, check=True,
                               capture_output=True, text=True, timeout=120)
    except RepositoryError:
        raise
    except subprocess.TimeoutExpired as exc:
        raise RepositoryError("Repository clone timed out.") from exc
    except (OSError, subprocess.CalledProcessError) as exc:
        raise RepositoryError("Repository clone failed.") from exc

    return destination
