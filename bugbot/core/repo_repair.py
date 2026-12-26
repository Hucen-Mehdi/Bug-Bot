"""URL-only repair. Keep the scanned checkout pristine and export only verified diffs."""

import hashlib
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from bugbot.agents.repair_tools import RepairTools, stable_failure, visible
from bugbot.core.errors import BugBotError
from bugbot.execution.runtime import capture
from bugbot.execution.sandbox import (
    _ignored_entries,
    remove_prepared_image,
    run_in_sandbox,
)
from bugbot.models.gateway import create_gateway
from bugbot.repository.context import select_evidence
from bugbot.repository.hypotheses import follow_up, investigate
from bugbot.repository.inspector import inspect_repository
from bugbot.repository.localize import seed
from bugbot.repository.manager import clone_repository
from bugbot.repository.scan import passed_tests, scan_checkout
from bugbot.storage.journal import Paused, digest, journal

SUPER_VL = "nvidia/nemotron-3.5-super-vl-120b-a12b"
NEMOTRON = "nvidia/nemotron-3.5-lightning-30b-a3b"
NVIDIA_URL = "https://integrate.api.nvidia.com/v1"


def _backup(settings):
    if not (
        settings.nemotron_fallback
        and settings.provider == "gemini"
        and settings.model == "gemini-helium"
    ):
        return None
    key = os.getenv("NVIDIA_API_KEY", "").strip()
    if not key:
        return None
    return create_gateway(
        replace(
            settings,
            provider="nvidia",
            model=NEMOTRON,
            base_url=NVIDIA_URL,
            api_key=key,
            nemotron_fallback=False,
        )
    )


def _settings(settings):
    settings.validate()
    if settings.provider == "nvidia" and (
        settings.model not in (NEMOTRON, SUPER_VL) or settings.base_url != NVIDIA_URL
    ):
        raise BugBotError("V2 only supports Nemotron Lightning or Super VL 120B on the NVIDIA endpoint.")
    if not math.isfinite(settings.max_cost_usd) or not 1 <= settings.model_max_tokens <= 32768:
        raise BugBotError("Invalid V2 budget or output token limit.")
    return replace(
        settings,
        tool_repair=True,
        model_retries=0,
        max_cost_usd=min(settings.max_cost_usd, 2.0),
        request_timeout_s=min(
            (480 if settings.local_thinking else 240) if settings.provider == "local" else 90,
            settings.request_timeout_s,
        ),
    )


def _command(*args):
    try:
        return subprocess.check_output(args, stderr=subprocess.DEVNULL, timeout=15).decode().strip()
    except (OSError, subprocess.SubprocessError) as exc:
        raise BugBotError("Cannot verify local repository or Docker image identity.") from exc


def _image_id(image):
    return _command("docker", "image", "inspect", "--format", "{{.Id}}", image)


def _tree(root):
    """Include untracked test overlays and manifests, exclude host metadata."""
    fingerprint = hashlib.sha256()
    for folder, dirs, files in os.walk(root):
        skip = _ignored_entries(folder, dirs + files)
        dirs[:] = sorted(set(dirs) - skip)
        for name in sorted(set(files) - skip):
            path = Path(folder) / name
            fingerprint.update(path.relative_to(root).as_posix().encode() + b"\0")
            h = hashlib.sha256()
            with path.open("rb") as f:
                for chunk in iter(lambda: f.read(131072), b""):
                    h.update(chunk)
            fingerprint.update(h.digest())
    return fingerprint.hexdigest()


def _summary(folder, state):
    report = {
        k: state[k]
        for k in (
            "status",
            "commit",
            "language",
            "tests",
            "model",
            "requests",
            "tokens",
            "seconds",
            "anchors",
            "reason",
            "incomplete",
        )
    }
    if state.get("provider") == "local":
        report["local_thinking"] = state.get("local_thinking", False)
    report["runtime"] = {
        k: v for k, v in state.get("runtime", {}).items() if k not in {"rows", "suite", "links"}
    }
    report["requests_by_model"] = state.get("requests_by_model", {})
    report["fallback"] = state.get("switched")
    report.update(
        run_id=folder.name,
        cost_estimate_usd=round(state["cost"], 6),
        candidates=len(state["checks"]),
        seconds=round(state["seconds"], 2),
    )
    if state["status"] == "verified":
        report["patch"] = str(folder / "verified.diff")
    return report


def _verify(state, tools, command, paths, root):
    key = digest(
        str(
            sorted((name, digest((tools.root / name).read_text(encoding="utf8"))) for name in paths)
        )
    )
    if key in state["checks"]:
        return state["checks"][key]
    if len(state["checks"]) >= state["attempts"]:
        raise BugBotError("Candidate limit reached.")
    if _tree(root) != state["tree"]:
        raise BugBotError("Source or tests changed during repair.")
    result = run_in_sandbox(
        state["image"],
        command,
        tools.root,
        timeout=min(90, tools.seconds()),
        executable_tmp=state["language"] == "go",
    )
    passed = passed_tests(state["language"], result)
    missing = (set(state["tests"]) | set(state["previously_passed"])) - passed
    ok = result.passed and not missing
    evidence = (result.stdout + "\n" + result.stderr)[-3500:]
    if missing:
        evidence += "\nMissing explicit passes: " + ", ".join(sorted(missing))[:500]
    check = {
        "passed": ok,
        "timed_out": result.timed_out,
        "output": evidence,
        "return_code": result.return_code,
        "passed_count": len(passed),
    }
    state["checks"][key] = check
    return check


def _run(folder, settings, log):
    state = log.state
    root = folder / "checkout" / state["name"]
    if state["status"] == "verified":
        patch = folder / "verified.diff"
        if (
            not patch.is_file()
            or hashlib.sha256(patch.read_bytes()).hexdigest() != state["patch_hash"]
        ):
            raise BugBotError("Exported patch is missing or changed.")
    if state["status"] in {"verified", "failed"}:
        return _summary(folder, state)
    if (state["provider"], state["model"]) != (settings.provider, settings.model):
        raise BugBotError("Resume requires the original provider and model.")
    if (
        _command("git", "-C", str(root), "rev-parse", "HEAD") != state["commit"]
        or _tree(root) != state["tree"]
    ):
        raise BugBotError("Checkout or tests changed since the checkpoint.")
    if _image_id(state["image"]) != state["image"]:
        raise BugBotError("The pinned test image is unavailable.")
    settings = replace(
        settings,
        max_cost_usd=min(settings.max_cost_usd, state["cap"]),
        model_max_tokens=state["output_limit"],
        prompt_budget_chars=state["context"],
        max_attempts=state["attempts"],
    )
    if settings.provider == "local" and settings.local_thinking != state.get("local_thinking", False):
        raise BugBotError("Resume requires the original local thinking setting.")
    gateway = create_gateway(settings)
    if settings.provider == "fake":
        gateway._provider.i = state["requests"]
    log.bind(gateway, _backup(settings) if state.get("allow_fallback") else None)
    if state.get("inflight"):
        state["incomplete"] = True
        state["inflight"] = False
    deadline = time.monotonic() + state["timeout"] - state["seconds"]
    state.update(status="running", reason="", trace=[])
    log.save()
    try:
        with tempfile.TemporaryDirectory(prefix="v2-", dir=folder) as temp:
            scratch = Path(temp) / "tree"
            shutil.copytree(root, scratch, ignore=_ignored_entries)
            if _tree(scratch) != state["tree"]:
                raise BugBotError("Workspace copy does not match the scanned source.")
            files = {}
            for item in inspect_repository(scratch):
                if visible(scratch, item.path):
                    try:
                        files[item.path] = (scratch / item.path).read_text(encoding="utf8")
                    except UnicodeDecodeError:
                        continue
            if not files:
                raise BugBotError("No supported source files.")
            task = "Fix the reproduced failures: " + ", ".join(state["tests"])
            failure = state["failure"]
            if state.get("stable_repair"):
                failure = stable_failure(failure)
            ranked = select_evidence(
                files, task, settings.prompt_budget_chars, failure_output=failure
            )
            tools = RepairTools(
                scratch,
                files,
                state["protected"],
                task,
                failure,
                ranked,
                settings,
                state["trace"],
                deadline,
            )
            tools.stable_repair = state.get("stable_repair", False)
            if "runtime" not in state and state["actions"]:
                # Existing journals must reproduce their original prompt hashes.
                state["runtime"] = {"status": "legacy_checkpoint"}
            if "runtime" not in state:
                # Leave enough time for at least one candidate and verification.
                remaining = int(deadline - time.monotonic()) - 60
                state["runtime"] = capture(
                    state["image"], scratch, state["command"], state["tests"], min(35, remaining)
                )
                log.save()
            if state.get("investigation") and "hypotheses" not in state:
                state["hypotheses"] = investigate(files, state["runtime"])
            leads = state.get("hypotheses", [])
            state["anchors"] = seed(tools, failure, state["tests"], state["runtime"], leads=leads)
            if state.get("bounded_investigation"):
                tools.bound_investigation(state["tests"])
            for _ in range(state["attempts"]):
                paths, diagnosis = tools.propose(log)
                check = _verify(state, tools, state["command"], paths, root)
                tools.trace[-1].update(passed=check["passed"], hypothesis=diagnosis.root_cause)
                log.save()
                if check["passed"]:
                    # Git generates a patch from the tested bytes. Never execute repo hooks.
                    _export(folder, root, scratch, paths, state)
                    state.update(status="verified", reason="Original failures passed by name.")
                    break
                tools.failed_test(check["output"])
                if (
                    not check["timed_out"]
                    and tools.remaining
                    and len(tools.tested) < state["attempts"]
                ):
                    lead = follow_up(tools, leads, paths, diagnosis.root_cause)
                    if lead and tools.stable_repair:
                        tools.next_lead = tools.history[-1]
                if check["timed_out"]:
                    raise BugBotError("Sandbox verification timed out.")
            else:
                raise BugBotError("Candidate limit reached without a verified fix.")
    except Paused as exc:
        state.update(status="paused", reason=str(exc))
    except BugBotError as exc:
        state.update(status="failed", reason=str(exc))
    log.save()
    return _summary(folder, state)


def _export(folder, root, scratch, paths, state):
    if _tree(root) != state["tree"]:
        raise BugBotError("Checkout changed before export.")
    # Use a separate local index containing only the affected paths.
    with tempfile.TemporaryDirectory(dir=folder) as tmp:

        def git(*args):
            return subprocess.check_output(
                ["git", "-C", tmp, "-c", "core.autocrlf=false", *args],
                stderr=subprocess.DEVNULL,
                timeout=15,
            )

        git("init", "-q")
        for name in paths:
            target = Path(tmp) / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(root / name, target)
        git("add", "-f", "--", *paths)
        for name in paths:
            shutil.copy2(scratch / name, Path(tmp) / name)
        diff = git("diff", "--no-ext-diff", "--no-textconv", "--", *paths)
        if not diff:
            raise BugBotError("Empty patch after verification.")
        patch = folder / "candidate.tmp"
        patch.write_bytes(diff)
        _command("git", "-C", str(root), "apply", "--check", str(patch))
        patch.replace(folder / "verified.diff")
        state["patch_hash"] = hashlib.sha256(diff).hexdigest()


def begin_repair(
    handoff, folder, settings, started, timeout, *, owns_image=False, protected_files=()
):
    root = handoff.repository
    commit = _command("git", "-C", str(root), "rev-parse", "HEAD")
    protected = [n.split("::")[0] for n in handoff.tests] if handoff.language == "python" else []
    protected = sorted(set(protected).union(protected_files))
    with journal(folder) as log:
        log.state.update(
            status="ready",
            investigation=True,
            bounded_investigation=True,
            stable_repair=True,
            local_thinking=settings.local_thinking,
            allow_fallback=settings.nemotron_fallback,
            name=root.name,
            commit=commit,
            language=handoff.language,
            command=list(handoff.command),
            image=_image_id(handoff.image),
            tag=handoff.image,
            owns_image=owns_image,
            tree=_tree(root),
            tests=list(handoff.tests),
            protected=protected,
            previously_passed=sorted(
                passed_tests(handoff.language, handoff.baseline, require_success=False)
            ),
            failure=(handoff.baseline.stdout + "\n" + handoff.baseline.stderr)[-8000:],
            timeout=timeout,
            seconds=time.monotonic() - started,
            provider=settings.provider,
            model=settings.model,
            output_limit=settings.model_max_tokens,
            cap=settings.max_cost_usd,
            context=settings.prompt_budget_chars,
            attempts=settings.max_attempts,
            request_cap=min(12, settings.max_attempts + 6),
            requests=0,
            tokens=0,
            cost=0.0,
            incomplete=False,
            actions=[],
            checks={},
            anchors=[],
            reason="",
        )
        log.save()
        return _run(folder, settings, log)


def repair_repository(url, settings, *, local_images=None, timeout=300):
    settings = _settings(settings)
    started = time.monotonic()
    folder = settings.workspace_root / "v2" / uuid4().hex
    folder.mkdir(parents=True)
    root = clone_repository(url, folder / "checkout", deadline=started + timeout)

    def begin(handoff):
        return begin_repair(
            handoff, folder, settings, started, timeout, owns_image=local_images is None
        )

    reports = scan_checkout(
        root, deadline=started + timeout, local_images=local_images, on_reproduced=begin
    )
    for report in reports:
        if "repair" in report:
            return report["repair"]
    return {
        "status": "no_reproduced_failure"
        if all(r["status"] == "tests_passed" for r in reports)
        else "inconclusive",
        "discovery": reports,
        "requests": 0,
    }


def resume_repair(run_id, settings):
    if not re.fullmatch("[0-9a-f]{32}", run_id):
        raise BugBotError("Invalid V2 run ID.")
    folder = settings.workspace_root / "v2" / run_id
    if folder.is_symlink() or not (folder / "run.sqlite").is_file():
        raise BugBotError("Unknown V2 run.")
    with journal(folder) as log:
        was_active = log.state["status"] in {"ready", "running", "paused"}
        result = _run(folder, _settings(settings), log)
        tag = log.state["tag"]
        if (
            was_active
            and result["status"] != "paused"
            and log.state["owns_image"]
            and re.fullmatch("bugbot-scan-[0-9a-f]{32}", tag)
        ):
            remove_prepared_image(tag)
        return result
