"""Main autonomous bug-fixing workflow."""

import json

from bugbot.core.errors import BugBotError
from bugbot.core.state import RunLifecycle, RunState
from bugbot.diagnosis.analyzer import analyze_bug
from bugbot.execution.sandbox import run_in_sandbox
from bugbot.models.gateway import create_gateway
from bugbot.patches.apply import apply_patch
from bugbot.patches.generator import generate_patch
from bugbot.patches.rollback import rollback_patch
from bugbot.repository.inspector import inspect_repository
from bugbot.repository.manager import clone_repository
from bugbot.storage.run_store import RunStore
from bugbot.validation.verifier import verify_fix


class Orchestrator:
    def __init__(self, settings):
        self.settings = settings
        self.gateway = create_gateway(settings)
        self.store = RunStore(settings.workspace_root / "history")

    def run(self, repo_url, description, test_command, image):
        lifecycle = RunLifecycle()
        record = {"repository": repo_url, "description": description}
        applied_patch = None
        repository = None

        def fail(error):
            if lifecycle.state not in {RunState.FAILED, RunState.COMPLETED}:
                lifecycle.transition(RunState.FAILED)
            record.update({
                "status": "failed",
                "error": str(error),
                "state_history": [s.value for s in lifecycle.history],
            })
            self.store.save(record)
            raise error

        try:
            lifecycle.transition(RunState.CLONING)
            repository = clone_repository(repo_url, self.settings.workspace_root)

            lifecycle.transition(RunState.REPRODUCING)
            baseline = run_in_sandbox(image, test_command, repository)

            if baseline.timed_out or baseline.passed:
                raise BugBotError(
                    "Bug reproduction inconclusive: baseline must fail without timing out."
                )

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

            lifecycle.transition(RunState.ANALYZING)
            diagnosis = analyze_bug(self.gateway, description, evidence)

            last_error = "All patch attempts failed."

            for attempt in range(1, self.settings.max_attempts + 1):
                lifecycle.transition(RunState.PATCHING)

                patch = generate_patch(
                    self.gateway,
                    description,
                    json.dumps({
                        "root_cause": diagnosis.root_cause,
                        "affected_files": diagnosis.affected_files,
                        "explanation": diagnosis.explanation,
                        "proposed_fix": diagnosis.proposed_fix,
                    }),
                    evidence,
                )

                apply_patch(repository, patch)
                applied_patch = patch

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
                    run_id = self.store.save(record)
                    return {"run_id": run_id, **record}

                last_error = verification.reason
                rollback_patch(repository, applied_patch)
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

            raise BugBotError(last_error)

        except Exception as exc:
            if applied_patch and repository:
                try:
                    rollback_patch(repository, applied_patch)
                except Exception as rollback_error:
                    exc = BugBotError(
                        f"{exc}; automatic rollback also failed: {rollback_error}"
                    )
            fail(exc)
