from types import SimpleNamespace

from bugbot.repository.scan import _test_failures
from simple_loop import failure_names


def classify(message, summary=True):
    text = "test_x.py::test_x FAILED [100%]\nE   " + message + "\n"
    if summary:
        text += "FAILED test_x.py::test_x - " + message + "\n"
    text += "1 failed in 0.5s"
    result = SimpleNamespace(stdout=text, stderr="", return_code=1, timed_out=False)
    return _test_failures("python", result)[0], failure_names(1, text)


def test_repo_symbol_only_in_completed_case():
    msg = "ImportError: cannot import name 'x' from 'pkg.mod' (/workspace/src/pkg/mod.py)"
    assert classify(msg) == ("test_failures", ["test_x.py::test_x"])
    assert classify(msg, False) == ("test_infrastructure_failed", [])


def test_external_imports_still_block():
    for path in ("/usr/lib/pkg/mod.py", "/workspace/.venv/site-packages/pkg/mod.py",
                 "/workspace/../pkg/mod.py", "/workspace/pkg/other.py"):
        msg = f"ImportError: cannot import name 'x' from 'pkg.mod' ({path})"
        assert classify(msg) == ("test_infrastructure_failed", [])
    assert classify("ModuleNotFoundError: No module named 'pkg'") == ("test_infrastructure_failed", [])
