from bugbot.execution.test_runner import TestResult, pytest_failure_nodes


def result(stdout, *, return_code=1, timed_out=False):
    return TestResult(("pytest",), return_code, stdout, "", 0, timed_out)


def test_accepts_only_failed_nodes_from_pinned_test_files():
    output = (
        "FAILED tests/test_other.py::test_error - AssertionError\n"
        "FAILED tests/test_target.py::test_regression[case one] - AssertionError\n"
        "1 failed, 4 passed in 0.33s\n"
    )
    assert pytest_failure_nodes(result(output), ["tests/test_target.py"]) == [
        "tests/test_target.py::test_regression[case one]"
    ]


def test_rejects_infrastructure_and_missing_test_failures():
    paths = ["tests/test_target.py"]
    failure = "FAILED tests/test_target.py::test_regression - AssertionError"
    assert not pytest_failure_nodes(result(failure, timed_out=True), paths)
    assert not pytest_failure_nodes(result(failure, return_code=5), paths)
    assert not pytest_failure_nodes(result("FAILED to run tests"), paths)
    assert not pytest_failure_nodes(
        result("ERROR collecting tests/test_target.py\n" + failure), paths
    )
    assert not pytest_failure_nodes(result("E   ModuleNotFoundError: missing\n" + failure), paths)



def test_recognizes_wrapped_pytest_subtest_failures():
    path = "tests/test_target.py"
    node = path + "::Tests::test_subtests"
    output = (
        "=== short test summary info ===\n"
        f"SUBFAILED(text='a') \n{node}\n"
        f"SUBFAILED(text='b') {node} - AssertionError\n"
        "2 failed, 4 passed in 0.33s\n"
    )
    assert pytest_failure_nodes(result(output), [path]) == [node]



def test_reproducer_checks_pinned_pytest_file(monkeypatch, tmp_path):
    from bugbot.agents import agents

    monkeypatch.setattr(agents, "run_in_sandbox", lambda *_: result(
        "FAILED tests/test_wrong.py::test_wrong - AssertionError"
    ))
    _, reproduced = agents.Reproducer().reproduce(
        "python", ["pytest", "-q"], tmp_path, "FAILED",
        expected_test_files=["tests/test_target.py"],
    )
    assert not reproduced
