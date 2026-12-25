"""Apply validated Git patches to repositories."""

import subprocess
from pathlib import Path

from bugbot.core.errors import PatchError
from bugbot.patches.parser import validate_patch


def apply_patch(repository: Path, patch: str) -> list[str]:
    repository = Path(repository).resolve()

    if not repository.is_dir():
        raise PatchError("Repository directory does not exist.")

    files = validate_patch(patch)

    try:
        subprocess.run(
            ["git", "-C", str(repository), "apply", "--check", "-"],
            input=patch.encode("utf-8"),
            capture_output=True,
            check=True,
            timeout=30,
        )

        subprocess.run(
            ["git", "-C", str(repository), "apply", "-"],
            input=patch.encode("utf-8"),
            capture_output=True,
            check=True,
            timeout=30,
        )
    except subprocess.CalledProcessError as exc:
        details = exc.stderr.decode("utf-8", errors="replace").strip()
        raise PatchError(f"Git rejected the patch: {details}") from exc
    except subprocess.TimeoutExpired as exc:
        raise PatchError("Patch application timed out.") from exc
    except OSError as exc:
        raise PatchError("Git execution failed.") from exc

    return files
