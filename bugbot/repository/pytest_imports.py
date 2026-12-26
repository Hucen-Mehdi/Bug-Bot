"""Distinguish failed imports during a pytest case from broken test setup."""
import re
from pathlib import PurePosixPath


def import_setup_error(output):
    for line in output.splitlines():
        error = re.match(r"^E\s+((?:ImportError|ModuleNotFoundError):.*)", line)
        if not error:
            continue
        message = error[1]
        local = re.fullmatch(
            r"ImportError: cannot import name '[^']+' from '([^']+)' "
            r"\(/workspace/([^()]+\.py)\)", message)
        if not local:
            return True
        path = PurePosixPath(local[2])
        module = local[1].replace(".", "/")
        if (path.is_absolute() or {"..", "site-packages", "dist-packages", ".venv", "venv"}
                .intersection(path.parts) or not any(
                    path.as_posix() == prefix + module + suffix
                    for prefix in ("", "src/") for suffix in (".py", "/__init__.py"))):
            return True
        if not re.search(r"^FAILED .+::.+ - " + re.escape(message) + r"\s*$", output, re.M):
            return True
    return False
