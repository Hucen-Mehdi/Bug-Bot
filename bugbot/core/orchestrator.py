"""Main autonomous bug-fixing workflow."""

import hashlib
import json
import subprocess
import time
from uuid import uuid4

from bugbot.agents.agents import Fixer, Planner, Reproducer, Reviewer
from bugbot.core.errors import BudgetExceededError, BugBotError, PatchError
from bugbot.core.state import RunLifecycle, RunState
from bugbot.execution.sandbox import (
    prepare_image,
    remove_prepared_image,
    run_in_sandbox,
)
from bugbot.github.pull_requests import publish_pull_request
from bugbot.models.gateway import create_gateway
from bugbot.patches.edit import EditFormatError, EditTargetError, apply_edits
from bugbot.patches.generator import RejectedPatch
from bugbot.repository.context import select_evidence, select_retry_evidence
from bugbot.repository.inspector import inspect_repository
from bugbot.repository.language import detect_languages
from bugbot.repository.manager import clone_repository
from bugbot.repository.scan import ConfirmedFailure, passed_tests, remaining_seconds
from bugbot.storage.run_store import RunStore
from bugbot.storage.state import RunStateStore
from bugbot.validation.verifier import verify_fix


def normalize_test_command(test_command):
    if isinstance(test_command, str):
        return ["sh", "-c", test_command]
    return test_command


def _edit_fingerprint(edits: list[dict]) -> str:
    normalized = [
        {key: edit[key].replace("\r\n", "\n") for key in ("path", "old", "new")}
        for edit in edits
    ]
    return hashlib.sha256(json.dumps(normalized, sort_keys=True).encode("utf-8")).hexdigest()


class RepeatedEditError(PatchError):
    """A proposed edit set was already tested and rejected."""


class Orchestrator:
    def __init__(self, settings):
        self.settings = settings
        self.gateway = create_gateway(settings)
        self.store = RunStore(settings.workspace_root / "history")

    def run(self, repo_url, description, test_command, image, expected_failure=None, publish_pr=False, pr_base="main", setup_command=None, parent_commit=None, fix_commit=None, test_files=None, snapshot_cache=None, *, handoff: ConfirmedFailure | None = None):
        test_command = normalize_test_command(test_command)
        self.gateway.reset_usage()
        self.gateway.run_deadline = handoff.deadline if handoff else None
        lifecycle = RunLifecycle()
        run_id = uuid4().hex
        state_store = RunStateStore(self.settings.workspace_root / "runs-state", run_id)
        inputs = {"repository": repo_url, "description": description,
                  "test_command": test_command, "image": image,
                  "expected_failure": expected_failure}
        state_store.event("started", inputs)
        state_store.snapshot({"run_id": run_id, "status": "running", "inputs": inputs})
        record = {"repository": repo_url, "description": description, "run_id": run_id}
        applied_patch = None
        repository = None
        phases = {}
        _phase_started = time.monotonic()

        def mark_phase(name):
            nonlocal _phase_started
            now = time.monotonic()
            phases[name] = round(phases.get(name, 0.0) + now - _phase_started, 1)
            self.last_phases = dict(phases)
            _phase_started = now

        def usage_snapshot():
            return {
                "requests": self.gateway.requests,
                "prompt_tokens": self.gateway.prompt_tokens,
                "completion_tokens": self.gateway.completion_tokens,
                "total_tokens": self.gateway.total_tokens,
                "usage_incomplete": self.gateway.usage_incomplete,
                "cost_usd": round(self.gateway.budget.spent_usd, 6) if self.gateway.budget else None,
                "cap_usd": self.gateway.budget.max_cost_usd if self.gateway.budget else None,
                "call_log": self.gateway.call_log,
            }

        def fail(error):
            record["phases"] = phases
            record["model_usage"] = usage_snapshot()
            if lifecycle.state not in {RunState.FAILED, RunState.COMPLETED}:
                lifecycle.transition(RunState.FAILED)
            record.update({
                "status": "failed",
                "error": str(error),
                "state_history": [s.value for s in lifecycle.history],
            })
            state_store.event("failed", {"error": str(error)})
            state_store.snapshot({"run_id": run_id, "status": "failed",
                                  "inputs": inputs, "error": str(error)})
            self.store.save(record)
            return record

        prepared_image = None
        try:
            lifecycle.transition(RunState.CLONING)
            if handoff:
                repository = handoff.repository
                record["reproduced_tests"] = list(handoff.tests)
                lifecycle.transition(RunState.REPRODUCING)
                baseline = handoff.baseline
            else:
                run_workspace = self.settings.workspace_root / "runs" / uuid4().hex
                run_workspace.mkdir(parents=True, exist_ok=False)
                if not isinstance(expected_failure, str) or not expected_failure.strip():
                    raise BugBotError("An expected_failure marker is required to verify reproduction.")
                repository = clone_repository(
                    repo_url, run_workspace, parent_commit=parent_commit,
                    fix_commit=fix_commit, test_files=test_files,
                    snapshot_cache=snapshot_cache)
                mark_phase("clone_s")
                if setup_command:
                    prepared_image = prepare_image(image, setup_command,
                                                   f"bugbot-prepared-{run_id[:12]}",
                                                   repository=repository)
                    image = prepared_image
                mark_phase("setup_s")
                lifecycle.transition(RunState.REPRODUCING)
                baseline, reproduced = Reproducer().reproduce(
                    image, test_command, repository, expected_failure,
                    expected_test_files=test_files)
                if not reproduced:
                    raise BugBotError(
                        "Bug reproduction inconclusive: expected failing test did not reproduce."
                    )
            record["languages"] = detect_languages(repository)
            record["workspace"] = str(repository)

            mark_phase("reproduce_s")
            record["expected_failure"] = expected_failure

            files = inspect_repository(repository)
            source_paths = {item.path for item in files}
            evidence = {}

            for item in files:
                path = repository / item.path
                try:
                    evidence[item.path] = path.read_text(
                        encoding="utf-8", errors="replace"
                    )
                except OSError:
                    continue

            if not evidence:
                raise BugBotError("No readable source files found.")

            baseline_tail = ((baseline.stdout or "") + (baseline.stderr or ""))[-4000:]
            candidates = evidence
            evidence = select_evidence(candidates, description, self.settings.prompt_budget_chars,
                                       failure_output=baseline_tail)
            lifecycle.transition(RunState.ANALYZING)
            diagnosis = Planner().plan(self.gateway, description, evidence, failure_output=baseline_tail)
            mark_phase("planner_s")

            last_error = "All patch attempts failed."
            latest_failure = baseline_tail
            edit_format = "blocks"
            failed_edit_sets: dict[str, RejectedPatch] = {}
            failed_diffs: dict[str, RejectedPatch] = {}
            rejected: RejectedPatch | None = None

            def refresh_evidence(paths):
                return select_retry_evidence(
                    candidates, description, self.settings.prompt_budget_chars,
                    failure_output=rejected.traceback if rejected else latest_failure,
                    attempted_paths=paths,
                    diagnosis_paths=diagnosis.affected_files, test_paths=test_files or (),
                )

            for attempt in range(1, self.settings.max_attempts + 1):
                # A failed fixer/reviewer/edit attempt leaves the lifecycle
                # in PATCHING; retrying must not re-transition into it
                # (bench run 1: 3/5 tasks died on patching -> patching).
                if lifecycle.state is not RunState.PATCHING:
                    lifecycle.transition(RunState.PATCHING)

                feedback = "Latest failing test output:\n" + latest_failure
                if attempt > 1:
                    feedback += "\nPrevious attempt rejected:\n" + last_error[:1800]
                edits = []
                try:
                    edits = Fixer().fix(self.gateway, description, diagnosis,
                                        evidence, feedback=feedback, edit_format=edit_format,
                                        rejected=rejected)
                    review = Reviewer().review(edits, diagnosis)
                    if not review.accepted:
                        raise PatchError(f"Reviewer rejected edits: {review.reason}")
                    fingerprint = _edit_fingerprint(edits)
                    if fingerprint in failed_edit_sets:
                        rejected = failed_edit_sets[fingerprint]
                        latest_failure = rejected.traceback[-4000:]
                        raise RepeatedEditError(
                            "This exact edit set already failed verification. Use a different change "
                            "that addresses the current failing test output."
                        )
                    changed = apply_edits(repository, edits, protected_paths=test_files or (),
                                          source_paths=source_paths)
                    applied_patch = changed
                    diff = subprocess.check_output(
                        ["git", "diff", "--no-ext-diff", "--no-textconv", "--no-color", "--", *sorted(changed)],
                        cwd=repository, timeout=10,
                    ).decode("utf-8", errors="replace")
                    if diff and diff in failed_diffs:
                        rejected = failed_diffs[diff]
                        latest_failure = rejected.traceback[-4000:]
                        subprocess.run(["git", "checkout", "--", *changed], cwd=repository,
                                       capture_output=True, timeout=60, check=True)
                        applied_patch = None
                        raise RepeatedEditError("This source diff already failed verification. Change the repair strategy.")
                except BudgetExceededError:
                    raise
                except BugBotError as exc:
                    last_error = str(exc)
                    attempted = [edit["path"] for edit in edits]
                    if isinstance(exc, EditFormatError):
                        if exc.path:
                            attempted.append(exc.path)
                        edit_format = "json" if edit_format == "blocks" else "blocks"
                    elif isinstance(exc, EditTargetError):
                        attempted.extend(exc.candidates)
                    state_store.event("edit_rejected", {
                        "attempt": attempt,
                        "cause": exc.code if isinstance(exc, EditFormatError) else type(exc).__name__,
                    })
                    if attempt == self.settings.max_attempts:
                        raise
                    evidence = refresh_evidence(attempted)
                    continue
                applied_patch = changed

                lifecycle.transition(RunState.VERIFYING)
                options = {}
                if handoff:
                    options = {
                        "timeout": remaining_seconds(handoff.deadline, 90),
                        "executable_tmp": handoff.language == "go",
                    }
                after_fix = run_in_sandbox(image, test_command, repository, **options)
                verification = verify_fix(baseline, after_fix)
                mark_phase("fix_verify_s")

                missing = set()
                if verification.passed and handoff:
                    missing = set(handoff.tests) - passed_tests(handoff.language, after_fix)
                if verification.passed and not missing:
                    if handoff:
                        record["verified_tests"] = list(handoff.tests)
                        record["diff"] = subprocess.check_output(
                            ["git", "diff", "--no-ext-diff", "--", *changed],
                            cwd=repository, timeout=remaining_seconds(handoff.deadline, 10),
                        ).decode("utf-8", errors="replace")
                        if not record["diff"]:
                            raise PatchError("Verification returned an empty source diff.")
                    lifecycle.transition(RunState.COMPLETED)
                    record.update({
                        "status": "completed",
                        "attempts": attempt,
                        "diagnosis": diagnosis.root_cause,
                        "affected_files": diagnosis.affected_files,
                        "verification": verification.reason,
                        "state_history": [s.value for s in lifecycle.history],
                    })
                    if publish_pr:
                        try:
                            branch = "bugbot/" + uuid4().hex[:12]
                            title = "Fix: " + " ".join(description.split())[:100]
                            body = "This pull request was produced by an autonomous agent I built. Please tell me if you would rather not receive such contributions.\n\n" + description + "\n\nLanguages: " + (", ".join(record.get("languages", [])) or "unknown") + "\nTests: " + repr(test_command) + "\n"
                            for cmd in (["git", "checkout", "-b", branch], ["git", "add", "--", *applied_patch], ["git", "-c", "user.name=Bug-Bot", "-c", "user.email=bugbot@localhost", "commit", "-m", title]):
                                subprocess.run(cmd, cwd=repository, check=True, capture_output=True, text=True, timeout=120)
                            record["pull_request_url"] = publish_pull_request(repository, repo_url, branch, title, body, base=pr_base)
                        except Exception as exc:
                            record["pull_request_error"] = f"{type(exc).__name__}: {exc}"
                    record["phases"] = phases
                    record["model_usage"] = usage_snapshot()
                    state_store.event("completed", {"attempts": attempt})
                    state_store.snapshot({"run_id": run_id, "status": "completed",
                                          "inputs": inputs, "record": record})
                    self.store.save(record)
                    return {"run_id": run_id, **record}

                post_fix_output = "\n".join((after_fix.stdout or "", after_fix.stderr or ""))
                if attempt < self.settings.max_attempts:
                    failed = RejectedPatch(diff, post_fix_output[-12000:], diagnosis.root_cause)
                    failed_edit_sets[fingerprint] = failed
                    if diff:
                        failed_diffs[diff] = failed
                state_store.event("verification_rejected", {"attempt": attempt})
                latest_failure = post_fix_output[-4000:]
                last_error = (f"Original failing tests did not report explicit passes: {', '.join(sorted(missing))}"
                              if missing else verification.reason)
                attempted = applied_patch
                subprocess.run(["git", "checkout", "--", *attempted],
                               cwd=repository, capture_output=True, timeout=60, check=True)
                applied_patch = None

                if attempt == self.settings.max_attempts:
                    raise BugBotError(last_error + "\nPost-fix test output (tail):\n" + latest_failure)

                evidence = refresh_evidence(attempted)

            raise BugBotError(last_error)

        except Exception as exc:
            if applied_patch and repository:
                subprocess.run(["git", "checkout", "--", *applied_patch],
                               cwd=repository, capture_output=True, timeout=60)
            failed = fail(exc)
            if handoff and isinstance(exc, BugBotError):
                return failed
            raise
        finally:
            if prepared_image:
                remove_prepared_image(prepared_image)
