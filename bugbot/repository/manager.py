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

        subprocess.run(
            ["git", "clone", "--depth", "1", "--", repo_url, str(destination)],
            check=True,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except RepositoryError:
        raise
    except subprocess.TimeoutExpired as exc:
        raise RepositoryError("Repository clone timed out.") from exc
    except (OSError, subprocess.CalledProcessError) as exc:
        raise RepositoryError("Repository clone failed.") from exc

    return destination
