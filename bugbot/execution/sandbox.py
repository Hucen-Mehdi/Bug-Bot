"""Docker-based isolation for untrusted repository tests."""

import os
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

    docker_command = [
        "docker", "run", "--rm",
        "--network", "none",
        "--memory", "2g",
        "--cpus", "2",
        "--pids-limit", "256",
        "--cap-drop", "ALL",
        "--user", f"{os.getuid()}:{os.getgid()}",
        "--security-opt", "no-new-privileges",
        "--read-only",
        "--tmpfs", "/tmp:rw,noexec,nosuid,size=256m",
        "--mount", f"type=bind,src={repository},dst=/workspace",
        "--workdir", "/workspace",
        image,
        *command,
    ]

    start = time.monotonic()

    try:
        result = subprocess.run(
            docker_command,
            capture_output=True,
            text=True,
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
            stdout=exc.stdout or "",
            stderr=exc.stderr or "",
            duration_s=time.monotonic() - start,
            timed_out=True,
        )
    except OSError as exc:
        raise SandboxError("Docker execution failed.") from exc
