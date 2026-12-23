"""Main autonomous bug-fixing workflow."""

import json
import subprocess
from uuid import uuid4

from bugbot.core.errors import BugBotError
from bugbot.core.state import RunLifecycle, RunState
from bugbot.diagnosis.analyzer import analyze_bug
from bugbot.execution.sandbox import run_in_sandbox
from bugbot.models.gateway import create_gateway
from bugbot.patches.edit import apply_edits
from bugbot.core.errors import PatchError
from bugbot.patches.generator import generate_edits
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
        self.settings = settings
        self.gateway = create_gateway(settings)
        self.store = RunStore(settings.workspace_root / "history")

    def run(self, repo_url, description, test_command, image, expected_failure=None, publish_pr=False, pr_base="main"):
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
            repository = clone_repository(repo_url, run_workspace)
            record["languages"] = detect_languages(repository)
            record["workspace"] = str(repository)

            lifecycle.transition(RunState.REPRODUCING)
            baseline = run_in_sandbox(image, test_command, repository)

            if baseline.timed_out or baseline.passed:
                raise BugBotError(
                    "Bug reproduction inconclusive: baseline must fail without timing out."
                )


            baseline_output = (baseline.stdout or "") + (baseline.stderr or "")
            if expected_failure not in baseline_output:
                raise BugBotError(
                    "Baseline failed, but the expected bug signature was not found."
                )

            record["expected_failure"] = expected_failure

            files = inspect_repository(repository)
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

            evidence = select_evidence(evidence, description, self.settings.prompt_budget_chars)
            lifecycle.transition(RunState.ANALYZING)
            diagnosis = analyze_bug(self.gateway, description, evidence)

            last_error = "All patch attempts failed."

            for attempt in range(1, self.settings.max_attempts + 1):
                lifecycle.transition(RunState.PATCHING)

                feedback = "" if attempt == 1 else last_error
                try:
                    edits = generate_edits(
                        self.gateway, description,
                        json.dumps({
                            "root_cause": diagnosis.root_cause,
                            "affected_files": diagnosis.affected_files,
                            "explanation": diagnosis.explanation,
                            "proposed_fix": diagnosis.proposed_fix,
                        }),
                        evidence, feedback=feedback,
                    )
                    changed = apply_edits(repository, edits)
                except (PatchError, BugBotError) as exc:
                    last_error = str(exc)
                    if attempt == self.settings.max_attempts:
                        raise BugBotError(last_error) from exc
                    continue
                applied_patch = changed

                lifecycle.transition(RunState.VERIFYING)
                after_fix = run_in_sandbox(image, test_command, repository)
                verification = verify_fix(baseline, after_fix)

                if verification.passed:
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
                            body = "Automated fix by Bug-Bot.\n\n" + description + "\n\nLanguages: " + (", ".join(record.get("languages", [])) or "unknown") + "\nTests: " + test_command + "\n"
                            for cmd in (["git", "checkout", "-b", branch], ["git", "add", "--", *diagnosis.affected_files], ["git", "-c", "user.name=Bug-Bot", "-c", "user.email=bugbot@localhost", "commit", "-m", title]):
                                subprocess.run(cmd, cwd=repository, check=True, capture_output=True, text=True, timeout=120)
                            record["pull_request_url"] = publish_pull_request(repository, repo_url, branch, title, body, base=pr_base)
                        except Exception as exc:
                            record["pull_request_error"] = f"{type(exc).__name__}: {exc}"
                    record["model_usage"] = usage_snapshot()
                    state_store.event("completed", {"attempts": attempt})
                    state_store.snapshot({"run_id": run_id, "status": "completed",
                                          "inputs": inputs, "record": record})
                    self.store.save(record)
                    return {"run_id": run_id, **record}

                last_error = verification.reason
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
            if applied_patch and repository:
                subprocess.run(["git", "checkout", "--", *applied_patch],
                               cwd=repository, capture_output=True, timeout=60)
            fail(exc)
