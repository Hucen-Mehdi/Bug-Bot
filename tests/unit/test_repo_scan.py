
import pytest

from bugbot.execution.test_runner import TestResult
from bugbot.repository.scan import _test_failures, scan_checkout


def result(output, code=1):
    return TestResult(("test",), code, output, "", 0.1, False)


@pytest.mark.parametrize(("language", "output", "test"), [
    ("python", "FAILED tests/test_calc.py::test_sum - AssertionError", "tests/test_calc.py::test_sum"),
    ("javascript", "not ok 1 - calculates the sum\n# tests 1\n# fail 1", "calculates the sum"),
    ("go", "--- FAIL: TestSum (0.00s)\nFAIL pkg 0.001s", "TestSum"),
])
def test_reports_a_named_functional_failure(language, output, test):
    assert _test_failures(language, result(output)) == ("test_failures", (test,))


@pytest.mark.parametrize(("language", "output", "code", "status"), [
    ("python", "no tests ran", 5, "no_tests"),
    ("javascript", "# tests 0", 0, "no_tests"),
    ("go", "? pkg [no test files]", 0, "no_tests"),
    ("javascript", "not ok 1 - test\nERR_MODULE_NOT_FOUND", 1, "test_infrastructure_failed"),
    ("go", "FAIL pkg [build failed]", 1, "test_infrastructure_failed"),
    ("python", "ERROR collecting example.py", 2, "test_infrastructure_failed"),
])
def test_does_not_report_infrastructure_or_empty_suite_as_bug(language, output, code, status):
    assert _test_failures(language, result(output, code)) == (status, ())


def test_discovery_runs_fixed_commands_and_rejects_unstable_failures(tmp_path, monkeypatch):
    import time

    from bugbot.repository import scan

    (tmp_path / "package.json").write_text('{"scripts":{"test":"not-a-bugbot-instruction"}}')
    results = iter([result("not ok 1 - flaky"), result("# tests 1\n# pass 1", 0)])
    calls = []

    def run(image, command, repo, timeout):
        calls.append(command)
        return next(results)

    monkeypatch.setattr(scan, "run_in_sandbox", run)
    report = scan_checkout(tmp_path, deadline=time.monotonic() + 10)
    assert report[0]["status"] == "unconfirmed_failure"
    assert calls == [["node", "--test", "--test-reporter=tap"]] * 2

def test_passing_witness_rejects_skips_and_unrelated_tests():
    from bugbot.repository.scan import passed_tests

    tap = "ok 1 - same name # SKIP not executed\nok 2 - other test\n"
    assert passed_tests("javascript", result(tap, 0)) == {"other test"}
    pytest_output = "test_calc.py::test_expected SKIPPED [50%]\ntest_calc.py::test_other PASSED [100%]\n"
    assert passed_tests("python", result(pytest_output, 0)) == {"test_calc.py::test_other"}
    go = '{"Action":"pass","Package":"example.org/one","Test":"TestSame"}\n'
    assert passed_tests("go", result(go, 0)) == {"example.org/one::TestSame"}


def test_javascript_rejects_an_ambiguous_failure_name():
    output = "not ok 1 - duplicated\nok 2 - duplicated\n# tests 2\n# fail 1"
    assert _test_failures("javascript", result(output)) == ("ambiguous_test_identity", ())
