"""GitHub repository cloning and workspace management."""

import os
import re
import subprocess
import time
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
    snapshot_cache: Path | None = None,
    deadline: float | None = None,
    full: bool = False,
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

    def limit(seconds):
        if deadline is None:
            return seconds
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RepositoryError("Repository checkout time budget exhausted.")
        return min(seconds, remaining)

    stage = "preparing the workspace"
    try:
        root.mkdir(parents=True, exist_ok=True)

        if destination.exists() or destination.is_symlink():
            raise RepositoryError(
                f"Destination already exists: {destination}"
            )

        stage = "cloning"
        clone_cmd = ["git", "clone", "-q", "-c", "core.autocrlf=false"]
        if full:
            if snapshot_cache or fix_commit or test_files:
                raise RepositoryError("Full checkout does not overlay benchmark files.")
            clone_cmd += ["--tags"]
            source = repo_url
        elif snapshot_cache is not None:
            if not parent_commit or not fix_commit or not snapshot_cache.is_dir():
                raise RepositoryError("Cached checkout requires both pinned revisions and a snapshot directory.")
            objects = (snapshot_cache.resolve() / "objects")
            if not objects.is_dir() or "\n" in objects.as_posix():
                raise RepositoryError("Invalid cached Git object directory.")
            subprocess.run(
                ["git", "init", "-q", "--", str(destination)],
                check=True, capture_output=True, timeout=limit(timeout),
            )
            alternates = destination / ".git" / "objects" / "info" / "alternates"
            alternates.write_bytes((objects.as_posix() + "\n").encode("utf-8"))
            subprocess.run(
                ["git", "-C", str(destination), "config", "core.autocrlf", "false"],
                check=True, capture_output=True, timeout=limit(timeout),
            )
        elif parent_commit:
            clone_cmd += ["--filter=blob:none", "--no-checkout"]
            source = repo_url
        else:
            clone_cmd += ["--depth", "1"]
            source = repo_url
        if snapshot_cache is None:
            clone_cmd += ["--", source, str(destination)]
            subprocess.run(clone_cmd, check=True, capture_output=True, timeout=limit(max(timeout, 600)))
        if parent_commit:
            def git(*args):
                return subprocess.run(
                    ["git", *args], cwd=destination, check=True, capture_output=True, timeout=limit(120),
                ).stdout

            stage = "validating pinned revisions"
            if not re.fullmatch(r"[0-9a-f]{7,40}\^?", parent_commit):
                raise RepositoryError("Invalid pinned parent revision.")
            if fix_commit and not re.fullmatch(r"[0-9a-f]{7,40}", fix_commit):
                raise RepositoryError("Invalid pinned fix revision.")
            if fix_commit:
                fix = git("rev-parse", "--verify", fix_commit + "^{commit}").decode().strip()
                headers = git("cat-file", "commit", fix).split(b"\n\n", 1)[0]
                first_parent = next((line[7:].decode("ascii") for line in headers.splitlines()
                                     if line.startswith(b"parent ")), "")
                if parent_commit.endswith("^") and fix.startswith(parent_commit[:-1]):
                    parent_commit = first_parent
                parent = git("rev-parse", "--verify", parent_commit + "^{commit}").decode().strip()
                if not first_parent or first_parent != parent:
                    raise RepositoryError("Pinned revisions do not match a fix and its first parent.")
            else:
                parent = git("rev-parse", "--verify", parent_commit + "^{commit}").decode().strip()
            stage = "checking out the parent"
            git("checkout", "-q", "--detach", parent)
            stage = "overlaying pinned test files"
            if test_files and not fix_commit:
                raise RepositoryError("Test overlay requires a pinned fix revision.")
            for path in test_files or ():
                rel = Path(path)
                if (rel.is_absolute() or "\\" in path or ":" in path or ".." in rel.parts
                        or ".git" in {part.lower() for part in rel.parts}):
                    raise RepositoryError("Invalid pinned test path.")
                target = destination / rel
                if (destination not in target.resolve().parents
                        or any(p.is_symlink() for p in (target, *target.parents)
                               if destination in p.parents)):
                    raise RepositoryError("Pinned test path crosses a symbolic link.")
                data = git("show", f"{fix}:{path}")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)

        if full and (destination / ".gitmodules").is_file():
            stage = "initializing submodules"
            subprocess.run(
                ["git", "-C", str(destination), "-c", "credential.helper=", "-c",
                 "protocol.allow=never", "-c", "protocol.https.allow=always",
                 "-c", "core.autocrlf=false", "submodule", "update", "--init", "--recursive"],
                check=True, capture_output=True, timeout=limit(180),
                env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_ALLOW_PROTOCOL": "https"})
    except RepositoryError:
        raise
    except subprocess.TimeoutExpired as exc:
        raise RepositoryError(f"Repository operation timed out while {stage}.") from exc
    except (OSError, subprocess.CalledProcessError) as exc:
        raise RepositoryError(f"Repository operation failed while {stage}.") from exc

    return destination
