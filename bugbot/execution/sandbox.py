"""Docker-based isolation for untrusted repository tests."""

import os
import re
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


def export_history(source: Path, dest: Path):
    """Rebuild a disposable Git database with no working files or local settings."""
    def git(root, *args, data=None):
        return subprocess.run(["git", "--no-replace-objects", "-C", str(root), *args],
                              check=True, input=data, capture_output=True, timeout=120).stdout

    head = git(source, "rev-parse", "--verify", "HEAD^{commit}").strip()
    tags = git(source, "for-each-ref", "--format=%(refname) %(objectname)", "refs/tags")
    objects = git(source, "rev-list", "--objects", "--no-object-names",
                  "--filter=blob:none", "HEAD", "--tags")
    git(dest, "init", "-q", "--template=")
    db = dest/".git"
    git(source, "pack-objects", str((db/"objects/pack/pack").resolve()), data=objects)
    if tags:
        git(dest, "update-ref", "--stdin",
            data=b"".join(b"create "+line+b"\n" for line in tags.splitlines()))
    (db/"HEAD").write_bytes(head+b"\n")
    # Never copy the host's generated config, reflog or hooks into Docker.
    (db/"config").unlink(missing_ok=True)
    shutil.rmtree(db/"logs", ignore_errors=True)


_NETWORK = re.compile(
    r"ReadTimeout|ConnectTimeout|ConnectionError|connection (?:reset|aborted|refused)|"
    r"temporary failure in name resolution|network is unreachable|read timed out|"
    r"incompleteRead|(?:HTTP|status code|response error)[: /\d.]*5\d\d", re.I)


def _install_attempt(command, timeout, log_path, attempt):
    try:
        result = subprocess.run(command, capture_output=True, timeout=timeout)
        output = result.stdout + b"\n" + result.stderr
    except subprocess.TimeoutExpired as exc:
        output = (exc.stdout or b"") + b"\n" + (exc.stderr or b"")
        raise
    finally:
        if log_path is not None and "output" in locals():
            with log_path.open("ab") as f:
                f.write(f"\n--- install attempt {attempt} ---\n".encode()+output)
    return result.returncode, output.decode("utf8", "replace")


def prepare_image(base_image: str, prepare_command: str, tag: str, *,
                  repository: Path | None = None, timeout: int = 600,
                  history: Path | None = None, install_log: Path | None = None,
                  constraints: list[str] | None = None) -> str:
    """Install dependencies using a disposable copy of the parent source."""
    deadline = time.monotonic()+timeout
    name = "bugbot-prepare-" + uuid4().hex
    with tempfile.TemporaryDirectory(prefix="bugbot-prepare-") as temp:
        mount = []
        if repository is not None:
            copy = Path(temp) / "repo"
            shutil.copytree(repository, copy, ignore=_ignored_entries, symlinks=True)
            if history is not None:
                export_history(history, copy)
            readonly = ",readonly" if history is not None or install_log is not None else ""
            mount = ["--mount", f"type=bind,src={copy},dst=/workspace{readonly}",
                     "--workdir", "/workspace"]
        if constraints:
            pins = Path(temp)/"constraints.txt"
            pins.write_bytes(("\n".join(constraints)+"\n").encode())
            mount.extend(["--mount", f"type=bind,src={pins},dst=/tmp/bb-constraints.txt,readonly"])
        try:
            command = ["docker", "run", "--name", name, "--cap-drop", "ALL",
                 *(["--network", "none", "--pull=never"] if os.getenv("BUGBOT_OFFLINE_SETUP") == "1" else []),
                 "--security-opt", "no-new-privileges", "--memory", "2g",
                 "--cpus", "2", "--pids-limit", "256", *mount,
                 base_image, "sh", "-c", prepare_command]
            for attempt in (1, 2):
                left = deadline-time.monotonic()
                if left <= 0:
                    raise SandboxError("Dependency preparation timed out.")
                rc, output = _install_attempt(command, left, install_log, attempt)
                if not rc:
                    break
                if (attempt == 2 or install_log is None or not _NETWORK.search(output)
                        or time.monotonic() >= deadline):
                    raise SandboxError(f"Prepare failed: {output[-500:]}")
                _remove_container(name)
            left = deadline-time.monotonic()
            if left <= 0:
                raise SandboxError("Dependency preparation timed out.")
            commit = subprocess.run(["docker", "commit", name, tag],
                                    capture_output=True, text=True, timeout=min(left, 120))
            if commit.returncode != 0:
                raise SandboxError(f"Prepare commit failed: {commit.stderr[-500:]}")
            return tag
        except subprocess.TimeoutExpired as exc:
            raise SandboxError("Dependency preparation timed out.") from exc
        finally:
            _remove_container(name)
