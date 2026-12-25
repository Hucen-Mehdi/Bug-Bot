"""Main autonomous bug-fixing workflow."""

from dataclasses import replace
import json
import subprocess
import time
from uuid import uuid4

from bugbot.agents.repair_tools import RepairTools, visible
from bugbot.core.errors import BugBotError
from bugbot.core.state import RunLifecycle, RunState
from bugbot.agents.agents import Fixer, Planner, Reproducer, Reviewer
from bugbot.execution.sandbox import prepare_image, run_in_sandbox
from bugbot.models.gateway import create_gateway
from bugbot.patches.edit import apply_edits
from bugbot.core.errors import PatchError
from bugbot.repository.inspector import inspect_repository
from bugbot.repository.context import select_evidence
from bugbot.github.pull_requests import publish_pull_request
from bugbot.repository.language import detect_languages
from bugbot.repository.manager import clone_repository
from bugbot.storage.run_store import RunStore
from bugbot.storage.state import RunStateStore
from bugbot.validation.verifier import verify_fix


def normalize_test_command(test_command):
    if isinstance(test_command, str):
        return ["sh", "-c", test_command]
    return test_command


class Orchestrator:
    def __init__(self, settings):
        if settings.tool_repair:
            settings = replace(settings, model_retries=0, max_cost_usd=min(2.0, settings.max_cost_usd),
                               request_timeout_s=min(90, settings.request_timeout_s))
        self.settings = settings
        self.gateway = create_gateway(settings)
        self.store = RunStore(settings.workspace_root / "history")

    def run(self, repo_url, description, test_command, image, expected_failure=None, publish_pr=False, pr_base="main", setup_command=None, parent_commit=None, fix_commit=None, test_files=None):
        test_command = normalize_test_command(test_command)
        self.gateway.reset_usage()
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
        deadline = time.monotonic() + 300
        tools = None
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
            raise error

        try:
            lifecycle.transition(RunState.CLONING)
            run_workspace = self.settings.workspace_root / "runs" / uuid4().hex
            run_workspace.mkdir(parents=True, exist_ok=False)
            if not isinstance(expected_failure, str) or not expected_failure.strip():
                raise BugBotError("An expected_failure marker is required to verify reproduction.")
            repository = clone_repository(
                repo_url, run_workspace, parent_commit=parent_commit,
                fix_commit=fix_commit, test_files=test_files)
            mark_phase("clone_s")
            if setup_command:
                # PREPARE phase: deps installed with network on, no
                # secrets, committed into the image the tests then run in.
                image = prepare_image(image, setup_command,
                                      f"bugbot-prepared-{run_id[:12]}")
            record["languages"] = detect_languages(repository)
            record["workspace"] = str(repository)

            mark_phase("setup_s")
            lifecycle.transition(RunState.REPRODUCING)
            baseline, reproduced = Reproducer().reproduce(
                image, test_command, repository, expected_failure)
            if self.settings.tool_repair:
                output = (baseline.stdout or "") + (baseline.stderr or "")
                reproduced = reproduced and expected_failure in output and baseline.return_code not in (125, 126, 127)
            if not reproduced:
                raise BugBotError(
                    "Bug reproduction inconclusive: baseline must fail "
                    "with the expected signature, without timing out."
                )

            mark_phase("reproduce_s")
            record["expected_failure"] = expected_failure

            files = inspect_repository(repository)
            evidence = {}

            for item in files:
                if self.settings.tool_repair and not visible(repository, item.path):
                    continue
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
            ranked = select_evidence(evidence, description, self.settings.prompt_budget_chars, failure_output=baseline_tail)
            lifecycle.transition(RunState.ANALYZING)
            if self.settings.tool_repair:
                record["tools"] = []
                tools = RepairTools(repository, evidence, test_files, description, baseline_tail,
                                    ranked, self.settings, record["tools"], deadline)
            else:
                evidence = ranked
                diagnosis = Planner().plan(self.gateway, description, evidence, failure_output=baseline_tail)
            mark_phase("planner_s")

            last_error = "All patch attempts failed."

            for attempt in range(1, self.settings.max_attempts + 1):
                # A failed fixer/reviewer/edit attempt leaves the lifecycle
                # in PATCHING; retrying must not re-transition into it
                # (bench run 1: 3/5 tasks died on patching -> patching).
                if lifecycle.state is not RunState.PATCHING:
                    lifecycle.transition(RunState.PATCHING)

                if tools:
                    changed, diagnosis = tools.propose(self.gateway)
                else:
                    feedback = ("Failing test output:\n" + baseline_tail) if attempt == 1 else last_error
                    try:
                        edits = Fixer().fix(self.gateway, description, diagnosis,
                                            evidence, feedback=feedback)
                        review = Reviewer().review(edits, diagnosis)
                        if not review.accepted:
                            raise PatchError(f"Reviewer rejected edits: {review.reason}")
                        changed = apply_edits(repository, edits, allowed_test_paths=diagnosis.affected_files)
                    except (PatchError, BugBotError) as exc:
                        # Loop, don't hard-fail: give model the error AND the
                        # exact current content of affected files so next
                        # attempt copies real text (Hussain 2026-12-26).
                        snippets = []
                        for rel in (diagnosis.affected_files or [])[:3]:
                            try:
                                snippets.append(f"--- {rel} (current, exact) ---\n" +
                                    (repository / rel).read_text(encoding="utf-8", errors="replace")[:6000])
                            except OSError:
                                pass
                        last_error = (str(exc) + "\nFix your edit using the exact "
                                      "current file content below.\n" + "\n".join(snippets))
                        if attempt == self.settings.max_attempts:
                            raise BugBotError(last_error) from exc
                        continue
                applied_patch = changed

                lifecycle.transition(RunState.VERIFYING)
                kwargs = {"timeout": tools.seconds()} if tools else {}
                after_fix = run_in_sandbox(image, test_command, repository, **kwargs)
                verification = verify_fix(baseline, after_fix)
                mark_phase("fix_verify_s")

                if verification.passed:
                    if tools:
                        tools.trace[-1]["passed"] = True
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
                            body = "This pull request was produced by an autonomous agent I built. Please tell me if you would rather not receive such contributions.\n\n" + description + "\n\nLanguages: " + (", ".join(record.get("languages", [])) or "unknown") + "\nTests: " + test_command + "\n"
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

                last_error = verification.reason + "\nPost-fix test output (tail):\n" + ((after_fix.stdout or "") + (after_fix.stderr or ""))[-4000:]
                if tools:
                    tools.failed_test(last_error)
                    applied_patch = None
                    if attempt == self.settings.max_attempts or after_fix.timed_out:
                        raise BugBotError(last_error)
                    continue
                subprocess.run(["git", "checkout", "--", *applied_patch],
                               cwd=repository, capture_output=True, timeout=60)
                applied_patch = None

                if attempt == self.settings.max_attempts:
                    raise BugBotError(last_error)

                evidence = {}
                for item in inspect_repository(repository):
                    path = repository / item.path
                    try:
                        evidence[item.path] = path.read_text(
                            encoding="utf-8", errors="replace"
                        )
                    except OSError:
                        continue
                evidence = select_evidence(evidence, description, self.settings.prompt_budget_chars)

            raise BugBotError(last_error)

        except Exception as exc:
            if tools:
                tools.restore()
            elif applied_patch and repository:
                subprocess.run(["git", "checkout", "--", *applied_patch],
                               cwd=repository, capture_output=True, timeout=60)
            fail(exc)
