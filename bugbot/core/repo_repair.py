"""Repair the first reproduced test failure found from a repository URL."""

import re
import subprocess
import time
from uuid import uuid4

from bugbot.core.config import Settings
from bugbot.core.errors import BugBotError
from bugbot.core.orchestrator import Orchestrator
from bugbot.repository.manager import clone_repository
from bugbot.repository.scan import ConfirmedFailure, remaining_seconds, scan_checkout


def repair_repository(repo_url: str, settings: Settings, *, timeout: int = 600) -> dict:
    settings.validate()
    start = time.monotonic()
    deadline = start + timeout
    workspace = settings.workspace_root / "runs" / uuid4().hex
    workspace.mkdir(parents=True, exist_ok=False)
    repository = clone_repository(repo_url, workspace, deadline=deadline)
    try:
        commit = subprocess.check_output(
            ["git", "-C", str(repository), "rev-parse", "HEAD"],
            text=True, timeout=remaining_seconds(deadline, 10), stderr=subprocess.DEVNULL,
        ).strip()
    except (OSError, subprocess.SubprocessError) as exc:
        raise BugBotError("Could not verify the scanned repository commit.") from exc


    def repair(handoff: ConfirmedFailure) -> dict:
        description = "Repair the behavior exposed by these reproduced tests:\n" + "\n".join(handoff.tests)
        pinned = []
        if handoff.language == "python":
            pinned = sorted({
                *(name.split("::", 1)[0] for name in handoff.tests),
                *re.findall(r"^([^\r\n]+?\.py)::", handoff.baseline.stdout, re.MULTILINE),
            })
        return Orchestrator(settings).run(
            repo_url, description, list(handoff.command), handoff.image,
            test_files=pinned, handoff=handoff,
        )

    scan = scan_checkout(repository, deadline=deadline, on_reproduced=repair)
    result = next((row["repair"] for row in scan if "repair" in row), None)
    if result is None:
        status = ("no_reproduced_failure"
                  if all(row["status"] == "tests_passed" for row in scan) else "inconclusive")
    else:
        status = "verified" if result["status"] == "completed" else "repair_failed"
    return {
        "status": status, "base_commit": commit, "workspace": str(repository),
        "budget_usd": settings.max_cost_usd, "discovery": scan,
        "model_requests": result["model_usage"]["requests"] if result else 0,
        "seconds": round(time.monotonic() - start, 2),
    }
