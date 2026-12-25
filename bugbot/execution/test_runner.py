"""Controlled subprocess execution for repository tests."""

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from bugbot.core.errors import SandboxError


@dataclass(frozen=True, slots=True)
class TestResult:
    __test__ = False  # not a pytest test class
    command: tuple[str, ...]
    return_code: int
    stdout: str
    stderr: str
    duration_s: float
    timed_out: bool

    @property
    def passed(self) -> bool:
        return self.return_code == 0 and not self.timed_out


def pytest_failure_nodes(result: TestResult, test_files: list[str]) -> list[str]:
    """Require a pytest test failure in a pinned test file."""
    if result.return_code != 1 or result.timed_out:
        return []
    output = result.stdout + "\n" + result.stderr
    if re.search(r"^(?:ERROR |E\s+(?:ImportError|ModuleNotFoundError):)", output, re.MULTILINE):
        return []
    summary = output.rsplit("short test summary info", 1)[-1]
    failures = re.finditer(
        r"^(?:FAILED[ \t]+|SUBFAILED\([^\r\n]*\)[ \t]*(?:\r?\n)?[ \t]*)"
        r"([^\r\n]+?)(?=[ \t]+-[ \t]+|\r?$)",
        summary, re.MULTILINE,
    )
    permitted = set(test_files)
    nodes = (match[1].strip() for match in failures)
    return list(dict.fromkeys(
        node for node in nodes
        if "::" in node and node.split("::", 1)[0] in permitted
    ))


def run_test(
    command: list[str],
    cwd: Path,
    timeout: int = 300,
) -> TestResult:
    if not command or not all(isinstance(arg, str) and arg for arg in command):
        raise ValueError("Command must contain non-empty strings.")
    if timeout <= 0:
        raise ValueError("Timeout must be positive.")

    cwd = Path(cwd).resolve()
    if not cwd.is_dir():
        raise SandboxError("Test working directory does not exist.")

    import time
    start = time.monotonic()

    try:
        result = subprocess.run(
            command,
            cwd=cwd,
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
            stdout=exc.stdout.decode(errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or ""),
            stderr=exc.stderr.decode(errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or ""),
            duration_s=time.monotonic() - start,
            timed_out=True,
        )
    except OSError as exc:
        raise SandboxError("Could not execute test command.") from exc
