"""Verify bug reproduction and fix results."""

from dataclasses import dataclass

from bugbot.core.errors import ValidationError
from bugbot.execution.test_runner import TestResult


@dataclass(frozen=True, slots=True)
class VerificationResult:
    reproduced: bool
    fixed: bool
    passed: bool
    reason: str


def verify_fix(
    baseline: TestResult,
    after_fix: TestResult,
) -> VerificationResult:
    if baseline.timed_out:
        raise ValidationError("Baseline test timed out; reproduction is inconclusive.")

    if baseline.passed:
        raise ValidationError("Bug was not reproduced; baseline tests passed.")

    if after_fix.timed_out:
        return VerificationResult(
            True, False, False, "Post-fix tests timed out."
        )

    if not after_fix.passed:
        return VerificationResult(
            True, False, False, "Post-fix tests still fail."
        )

    return VerificationResult(
        True, True, True, "Bug reproduced before fix and tests pass after fix."
    )
