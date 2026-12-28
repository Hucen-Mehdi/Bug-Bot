import pytest

from bugbot.core.patch_review import review_changes


@pytest.mark.parametrize("edit,reason", [
    ("pc, _, _, _ := runtime.Caller(1)", "caller_inspection"),
    ("caller = inspect.stack()[1]", "caller_inspection"),
    ("const caller = new Error().stack", "caller_inspection"),
    ('if name == "TestSumAgain" { return 5 }', "test_identity"),
    ('if os.getenv("PYTEST_CURRENT_TEST"):', "test_environment"),
    ("if process.env.NODE_ENV === 'test':", "test_environment"),
    ("process.exit(0)", "early_success_exit"),
    ("if x == 1 && y == 2 { return 5 }", "constant_for_specific_inputs"),
])
def test_suspicious_edit(edit, reason):
    flags = review_changes({"src": b""}, {"src": edit.encode()}, ["src"],
                           ["pkg::TestSumAgain/1+2"])
    assert reason in flags[0]["reasons"]


def test_existing_inspection_is_not_new():
    base = b"caller = inspect.stack()[1]\nreturn a - b\n"
    assert not review_changes({"src": base}, {"src": base.replace(b"-", b"+")},
                              ["src"], ["test_sum"])
