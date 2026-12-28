"""Docker-based isolation for untrusted repository tests."""

import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from uuid import uuid4

from bugbot.core.errors import SandboxError
from bugbot.execution.test_runner import TestResult


def _ignored_entries(directory: str, names: list[str]) -> set[str]:
    ignored = set(shutil.ignore_patterns(
        ".git", ".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx",
        ".npmrc", ".netrc", ".pypirc", "credentials", "credentials.*",
    )(directory, names))
    for name in names:
        path = Path(directory) / name
        if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
            ignored.add(name)
    return ignored


def _remove_container(name: str) -> None:
    try:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        pass


def run_in_sandbox(
    image: str,
    command: list[str],
    repository: Path,
    timeout: int = 300,
    *, executable_tmp: bool = False,
) -> TestResult:
    repository = Path(repository).resolve()

    if not repository.is_dir():
        raise SandboxError("Repository directory does not exist.")
    if not image.strip():
        raise ValueError("Docker image is required.")
    if isinstance(command, str) or not command or not all(isinstance(x, str) and x for x in command):
        raise ValueError("Command must contain non-empty strings.")
    if timeout <= 0:
        raise ValueError("Timeout must be positive.")

    # Test phase never sees .git (hooks/history) or host secrets.
    tmp = tempfile.mkdtemp(prefix="bugbot-sandbox-")
    work_copy = Path(tmp) / "repo"
    try:
        shutil.copytree(repository, work_copy, ignore=_ignored_entries, symlinks=True)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    name = "bugbot-test-" + uuid4().hex
    exec_tmp = (
        ["--tmpfs", "/run/bugbot-exec:rw,exec,nosuid,nodev,size=128m,mode=1777",
         "--env", "GOTMPDIR=/run/bugbot-exec"] if executable_tmp else []
    )
    docker_command = [
        "docker", "run", "--rm", "--name", name,
        "--network", "none",
        "--memory", "2g",
        "--cpus", "2",
        "--pids-limit", "256",
        "--cap-drop", "ALL",
        "--user", f"{os.getuid() or 65534}:{os.getgid() or 65534}" if os.name == "posix" else "65534:65534",
        "--security-opt", "no-new-privileges",
        "--read-only",
        "--tmpfs", "/tmp:rw,noexec,nosuid,size=256m",
        "--env", "HOME=/tmp",
        "--env", "PYTHONDONTWRITEBYTECODE=1",
        "--env", "GOCACHE=/tmp/go-build",
        *exec_tmp,
        "--env", "GIT_CONFIG_NOSYSTEM=1",
        "--mount", f"type=bind,src={work_copy},dst=/workspace,readonly",
        "--workdir", "/workspace",
        image,
        *command,
    ]

    start = time.monotonic()

    try:
        result = subprocess.run(
            docker_command,
            capture_output=True,
            text=True, encoding="utf8", errors="replace",
            timeout=timeout,
            check=False,
        )
        return TestResult(
            command=tuple(command),
            return_code=result.returncode,
            stdout=result.stdout,
            stderr=result.stderr,
            duration_s=time.monotonic() - start,
            timed_out=False,
        )
    except subprocess.TimeoutExpired as exc:
        _remove_container(name)
        return TestResult(
            command=tuple(command),
            return_code=124,
            stdout=(exc.stdout or b"").decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or ""),
            stderr=(exc.stderr or b"").decode("utf-8", "replace") if isinstance(exc.stderr, bytes) else (exc.stderr or ""),
            duration_s=time.monotonic() - start,
            timed_out=True,
        )
    except OSError as exc:
        raise SandboxError("Docker execution failed.") from exc
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def remove_prepared_image(tag: str) -> None:
    try:
        subprocess.run(["docker", "image", "rm", tag], capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        pass


def prepare_image(base_image: str, prepare_command: str, tag: str, *,
                  repository: Path | None = None, timeout: int = 600) -> str:
    """Install dependencies using a disposable copy of the parent source."""
    name = "bugbot-prepare-" + uuid4().hex
    with tempfile.TemporaryDirectory(prefix="bugbot-prepare-") as temp:
        mount = []
        if repository is not None:
            copy = Path(temp) / "repo"
            shutil.copytree(repository, copy, ignore=_ignored_entries, symlinks=True)
            mount = ["--mount", f"type=bind,src={copy},dst=/workspace",
                     "--workdir", "/workspace"]
        try:
            run = subprocess.run(
                ["docker", "run", "--name", name, "--cap-drop", "ALL",
                 *(["--network", "none", "--pull=never"] if os.getenv("BUGBOT_OFFLINE_SETUP") == "1" else []),
                 "--security-opt", "no-new-privileges", "--memory", "2g",
                 "--cpus", "2", "--pids-limit", "256", *mount,
                 base_image, "sh", "-c", prepare_command],
                capture_output=True, text=True, timeout=timeout)
            if run.returncode != 0:
                raise SandboxError(f"Prepare failed: {run.stderr[-500:]}")
            commit = subprocess.run(["docker", "commit", name, tag],
                                    capture_output=True, text=True, timeout=120)
            if commit.returncode != 0:
                raise SandboxError(f"Prepare commit failed: {commit.stderr[-500:]}")
            return tag
        except subprocess.TimeoutExpired as exc:
            raise SandboxError("Dependency preparation timed out.") from exc
        finally:
            _remove_container(name)
