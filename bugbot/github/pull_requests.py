"""GitHub branch publishing and pull request creation."""

import re
import subprocess
from pathlib import Path
from urllib.parse import urlparse

from bugbot.core.errors import BugBotError


def repository_name(repo_url: str) -> str:
    parsed = urlparse(repo_url)
    parts = parsed.path.strip("/").removesuffix(".git").split("/")

    if parsed.hostname != "github.com" or parsed.scheme != "https":
        raise BugBotError("Invalid GitHub repository URL.")

    if len(parts) != 2 or not all(parts):
        raise BugBotError("Invalid GitHub repository path.")

    return "/".join(parts)


def publish_pull_request(
    repository: Path,
    repo_url: str,
    branch: str,
    title: str,
    body: str,
    base: str = "main",
) -> str:
    repository = Path(repository).resolve()
    repo = repository_name(repo_url)

    if not repository.is_dir():
        raise BugBotError("Repository directory does not exist.")

    for value in (branch, base):
        if not re.fullmatch(r"[A-Za-z0-9._/-]+", value):
            raise ValueError("Invalid Git branch name.")

    if not title.strip() or not body.strip():
        raise ValueError("PR title and body are required.")

    try:
        subprocess.run(
            ["git", "-C", str(repository), "push", "-u", "origin", branch],
            capture_output=True,
            text=True,
            check=True,
            timeout=120,
        )

        result = subprocess.run(
            [
                "gh", "pr", "create",
                "--repo", repo,
                "--head", branch,
                "--base", base,
                "--title", title,
                "--body", body,
            ],
            capture_output=True,
            text=True,
            check=True,
            timeout=120,
        )
        return result.stdout.strip()

    except subprocess.CalledProcessError as exc:
        raise BugBotError("GitHub publishing or PR creation failed.") from exc
    except subprocess.TimeoutExpired as exc:
        raise BugBotError("GitHub operation timed out.") from exc
    except OSError as exc:
        raise BugBotError("Git or GitHub CLI is unavailable.") from exc
