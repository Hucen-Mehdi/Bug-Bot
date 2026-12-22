"""Safely reverse an applied Git patch."""

import subprocess
from pathlib import Path

from bugbot.core.errors import PatchError
from bugbot.patches.parser import validate_patch


def rollback_patch(repository: Path, patch: str) -> list[str]:
    repository = Path(repository).resolve()

    if not repository.is_dir():
        raise PatchError("Repository directory does not exist.")

    files = validate_patch(patch)

    try:
        subprocess.run(
            ["git", "-C", str(repository), "apply", "--reverse", "--check", "-"],
            input=patch,
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        )

        subprocess.run(
            ["git", "-C", str(repository), "apply", "--reverse", "-"],
            input=patch,
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        )
    except subprocess.CalledProcessError as exc:
        raise PatchError("Patch rollback failed.") from exc
    except subprocess.TimeoutExpired as exc:
        raise PatchError("Patch rollback timed out.") from exc
    except OSError as exc:
        raise PatchError("Git rollback execution failed.") from exc

    return files
