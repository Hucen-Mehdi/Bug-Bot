"""Docker-based isolation for untrusted repository tests."""

import os
import shutil
import tempfile
import subprocess
import time
from pathlib import Path

from bugbot.core.errors import SandboxError
from bugbot.execution.test_runner import TestResult


def run_in_sandbox(
    image: str,
    command: list[str],
    repository: Path,
    timeout: int = 300,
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
    shutil.copytree(repository, work_copy,
                    ignore=shutil.ignore_patterns(".git", ".env", "*.pem", "*.key"))
    docker_command = [
        "docker", "run", "--rm",
        "--network", "none",
        "--memory", "2g",
        "--cpus", "2",
        "--pids-limit", "256",
        "--cap-drop", "ALL",
        "--user", f"{os.getuid()}:{os.getgid()}" if os.name == "posix" else "65534:65534",
        "--security-opt", "no-new-privileges",
        "--read-only",
        "--tmpfs", "/tmp:rw,noexec,nosuid,size=256m",
        "--env", "HOME=/tmp",
        "--env", "GIT_CONFIG_NOSYSTEM=1",
        "--mount", f"type=bind,src={work_copy},dst=/workspace",
        "--workdir", "/workspace",
        image,
        *command,
    ]

    start = time.monotonic()

    try:
        result = subprocess.run(
            docker_command,
            capture_output=True,
            text=True, encoding='utf-8', errors='replace',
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
        return TestResult(
            command=tuple(command),
            return_code=124,
            stdout=exc.stdout.decode("utf8", "replace") if isinstance(exc.stdout, bytes) else exc.stdout or "",
            stderr=exc.stderr.decode("utf8", "replace") if isinstance(exc.stderr, bytes) else exc.stderr or "",
            duration_s=time.monotonic() - start,
            timed_out=True,
        )
    except OSError as exc:
        raise SandboxError("Docker execution failed.") from exc
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def prepare_image(base_image: str, prepare_command: str, tag: str,
                  timeout: int = 600) -> str:
    """PREPARE phase: network on, no mounts, no secrets; commit image."""
    name = "bugbot-prepare-" + tag.replace(":", "-").replace("/", "-")
    subprocess.run(["docker", "rm", "-f", name], capture_output=True)
    try:
        run = subprocess.run(
            ["docker", "run", "--name", name, "--cap-drop", "ALL",
             "--security-opt", "no-new-privileges", "--memory", "2g",
             "--cpus", "2", base_image, "sh", "-c", prepare_command],
            capture_output=True, text=True, timeout=timeout)
        if run.returncode != 0:
            raise SandboxError(f"Prepare failed: {run.stderr[-500:]}")
        commit = subprocess.run(["docker", "commit", name, tag],
                                capture_output=True, text=True, timeout=120)
        if commit.returncode != 0:
            raise SandboxError(f"Prepare commit failed: {commit.stderr[-500:]}")
        return tag
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)

