import unittest

from bugbot.core.errors import ValidationError
from bugbot.execution.test_runner import TestResult
from bugbot.validation.verifier import verify_fix


def result(passed=False, timed_out=False):
    return TestResult(
        command=("pytest",),
        return_code=0 if passed else 1,
        stdout="",
        stderr="",
        duration_s=1.0,
        timed_out=timed_out,
    )


class VerifierTests(unittest.TestCase):
    def test_accepts_successful_fix(self):
        verification = verify_fix(result(), result(passed=True))
        self.assertTrue(verification.passed)
        self.assertTrue(verification.reproduced)
        self.assertTrue(verification.fixed)

    def test_rejects_passing_baseline(self):
        with self.assertRaises(ValidationError):
            verify_fix(result(passed=True), result(passed=True))

    def test_rejects_timed_out_baseline(self):
        with self.assertRaises(ValidationError):
            verify_fix(result(timed_out=True), result(passed=True))

    def test_rejects_failed_post_fix_tests(self):
        verification = verify_fix(result(), result())
        self.assertFalse(verification.passed)
        self.assertFalse(verification.fixed)

    def test_rejects_timed_out_post_fix_tests(self):
        verification = verify_fix(result(), result(timed_out=True))
        self.assertFalse(verification.passed)

    def test_verification_reason_is_present(self):
        verification = verify_fix(result(), result(passed=True))
        self.assertTrue(verification.reason)


if __name__ == "__main__":
    unittest.main()
