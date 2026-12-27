import json
from unittest.mock import patch

import pytest

import simple_loop as loop


MOCHA = {"language": "javascript", "test": "npx mocha test/a.js"}
NODE = {"language": "javascript", "test": "node --test test/a.js"}
GO = {"language": "go", "test": "go test ."}


def mocha(red, green):
    def cases(names):
        return [{"fullTitle": name} for name in names]
    return json.dumps({"stats": {"tests": len(red)+len(green), "passes": len(green),
                                  "failures": len(red), "pending": 0},
                       "failures": cases(red), "passes": cases(green)})


def test_reporter_arguments_stay_language_specific():
    assert loop.check_command(MOCHA) == MOCHA["test"] + " --reporter json"
    assert loop.check_command(NODE) == NODE["test"]
    assert loop.check_command(GO) == GO["test"]
    assert loop.check_command({"test": "pytest"}) == "pytest --verbosity=2"


def test_mocha_preserves_passing_duplicate_counts():
    task = dict(MOCHA, baseline=["bug"])
    with patch.object(loop, "sh", return_value=(1, mocha(["bug"], ["x", "x"]))):
        assert loop.preflight(task, "box", lambda e: None)
    assert loop.verified(task, 0, mocha([], ["x", "x", "bug"]))
    assert not loop.verified(task, 0, mocha([], ["x", "bug"]))
    assert not loop.verified(task, 0, mocha([], ["x", "x", "other"]))
    assert not loop.named_failures(task, 1, mocha(["bug"], ["bug"]))
    assert not loop.named_failures(task, 2, mocha(["bug", "bug"], []))


def test_nested_tap_excludes_parent_suites():
    out = """TAP version 13
    ok 1 - good
    not ok 2 - bad
      ---
      code: 'ERR_ASSERTION'
      ...
not ok 1 - parent
  ---
  type: 'suite'
  code: 'ERR_TEST_FAILURE'
  ...
# pass 1
# fail 1
"""
    assert loop.javascript_cases(NODE, 1, out) == (["bad"], ["good"])
    assert not loop.named_failures(NODE, 1, out.replace("ERR_ASSERTION", "ERR_TEST_FAILURE"))
    assert not loop.named_failures(NODE, 1, out.split("# pass")[0])


@pytest.mark.parametrize("task,out", [(MOCHA, "Cannot find module"), (NODE, "SyntaxError"),
                                      (GO, "FAIL example [build failed]")])
def test_preflight_blocks_model_on_setup_errors(task, out):
    with patch.object(loop, "sh", return_value=(1, out)), patch.object(loop, "chat") as chat:
        assert loop.agent("fake", dict(task, baseline=["bug"]), "box",
                          lambda e: None, 1) == ("environment error", 0, 0)
        chat.assert_not_called()


def test_go_named_success_includes_green_tests():
    task = dict(GO, baseline=["TestBug"], passing=["TestOK"])
    assert not loop.verified(task, 0, "ok package (cached)")
    assert not loop.verified(task, 0, "--- PASS: TestBug (0s)")
    assert loop.verified(task, 0, "--- PASS: TestBug (0s)\n--- PASS: TestOK (0s)")


def test_dev_dependency_only(tmp_path):
    (tmp_path / "package.json").write_text('{"dependencies":{"keep":"1.0.0"}}')
    task = dict(MOCHA, fix_commit="abc")
    changed = {"devDependencies":{"keep":"2.0.0", "tool":"^14.0.0"},
               "dependencies":{"runtime":"1.0.0"}}
    with patch.object(loop, "must", return_value=json.dumps(changed)):
        assert loop.extra_test_dependencies(tmp_path, task) == ["tool@^14.0.0"]
    with patch.object(loop, "must", return_value='{"devDependencies":{"tool":"file:../other"}}'):
        with pytest.raises(ValueError):
            loop.extra_test_dependencies(tmp_path, task)


def test_runtime_editor_hints():
    assert "node heredoc" in loop.editor_prompt(loop.FIX, "javascript")
    assert "python3 heredoc" in loop.editor_prompt(loop.FIX, "go")
    assert loop.editor_prompt(loop.FIX, "python") == loop.FIX


def test_javascript_done_does_not_accept_missing_case():
    task = dict(MOCHA, baseline=["bug"])
    results = [(1, mocha(["bug"], ["green"])), (0, mocha([], ["green"])),
               (0, mocha([], ["bug", "green"]))]
    with patch.object(loop, "sh", side_effect=results), patch.object(loop, "source_state", return_value="hash"), \
         patch.object(loop, "chat", return_value=("DONE", 1)):
        assert loop.agent("fake", task, "box", lambda e: None, 1) == ("done", 2, 2)


def test_runtime_lockfile_and_real_edit():
    original = {"lib/a.js": b"old"}
    before = {**original, "package-lock.json": b"generated"}
    task = dict(MOCHA, test_files=["test/a.js"])
    assert loop.source_changes(task, original, before, before) == []
    assert loop.source_changes(task, original, before, {**before, "lib/a.js": b"new"}) == ["lib/a.js"]
    for after in [original, {**before, "package-lock.json": b"edited"},
                  {**before, "test/a.js": b"new"}, {**before, "generated.js": b"extra"}]:
        with pytest.raises(ValueError):
            loop.source_changes(task, original, before, after)


def test_reject_changes_to_tracked_lockfile_and_go_tests():
    for task, name in [(MOCHA, "package-lock.json"), (GO, "source_test.go")]:
        old = {name: b"old"}
        with pytest.raises(ValueError):
            loop.source_changes(dict(task, test_files=[]), old, old, {name: b"new"})
