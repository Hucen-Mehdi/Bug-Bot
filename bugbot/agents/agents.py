"""Step 8: agent split with typed handoffs and per-agent tool allowlists.

Planner    -> diagnosis (hypothesis + affected files); tools: read evidence
Reproducer -> baseline verdict; tools: run tests in sandbox
Fixer      -> search/replace edits; tools: read evidence, propose edits
Reviewer   -> accept/reject the edit set before verification;
              deterministic checks, no model call, no write tools

Agents exchange typed values, never shared chat history. The
orchestrator (code) owns state transitions, budget and rollback.
"""

import json
from dataclasses import dataclass

from bugbot.diagnosis.analyzer import Diagnosis, analyze_bug
from bugbot.execution.sandbox import run_in_sandbox
from bugbot.execution.test_runner import pytest_failure_nodes
from bugbot.patches.edit import BLOCKED_PARTS
from bugbot.patches.generator import RejectedPatch, generate_edits

TOOL_ALLOWLIST = {
    "planner": {"read_evidence"},
    "reproducer": {"run_tests"},
    "fixer": {"read_evidence", "propose_edits"},
    "reviewer": {"read_diff"},
}

MAX_EDIT_FILES = 5
MAX_EDIT_CHARS = 20000


@dataclass(frozen=True)
class Review:
    accepted: bool
    reason: str


class Planner:
    def plan(self, gateway, description, evidence, failure_output="") -> Diagnosis:
        return analyze_bug(gateway, description, evidence, failure_output=failure_output)


class Reproducer:
    def reproduce(self, image, test_command, repository, expected_failure, *,
                  expected_test_files=None):
        baseline = run_in_sandbox(image, test_command, repository)
        output = (baseline.stdout or "") + (baseline.stderr or "")
        infrastructure = any(marker in output for marker in (
            "ModuleNotFoundError:", "command not found", "No module named",
            "no tests ran", "no tests to run", "No tests found", "ERROR collecting",
        ))
        reproduced = (
            baseline.return_code not in (0, 124, 125, 126, 127)
            and not baseline.timed_out
            and not infrastructure
            and (not expected_failure or expected_failure in output)
        )
        if reproduced and expected_test_files and all(
            path.endswith(".py") for path in expected_test_files
        ) and any("pytest" in arg for arg in test_command):
            reproduced = bool(pytest_failure_nodes(baseline, expected_test_files))
        return baseline, reproduced


class Fixer:
    def fix(self, gateway, description, diagnosis: Diagnosis, evidence,
            feedback: str = "", *, edit_format: str = "blocks",
            rejected: RejectedPatch | None = None) -> list[dict]:
        return generate_edits(
            gateway, description,
            json.dumps({
                "root_cause": diagnosis.root_cause,
                "affected_files": diagnosis.affected_files,
                "explanation": diagnosis.explanation,
                "proposed_fix": diagnosis.proposed_fix,
            }),
            evidence, feedback=feedback, edit_format=edit_format, rejected=rejected,
        )


class Reviewer:
    """Fresh-eyes check of an edit set; rejects scope creep and danger."""

    def review(self, edits: list[dict], diagnosis: Diagnosis) -> Review:
        if not edits:
            return Review(False, "No edits proposed.")
        files = {e["path"] for e in edits}
        if len(files) > MAX_EDIT_FILES:
            return Review(False, f"Edits touch {len(files)} files; keep the fix small.")
        total = sum(len(e["old"]) + len(e["new"]) for e in edits)
        if total > MAX_EDIT_CHARS:
            return Review(False, "Edit set is too large for a minimal fix.")
        for path in files:
            parts = set(path.split("/"))
            if BLOCKED_PARTS & parts or path.startswith("../"):
                return Review(False, f"Edit touches blocked path: {path}")
            if "test" in path.lower() and path not in diagnosis.affected_files:
                return Review(False, f"Edit modifies a test not in the diagnosis: {path}")
        return Review(True, "Edit set is small, in scope, and safe to verify.")
