"""Offline replay must account for tasks even when there is no applied patch."""

import json
from types import SimpleNamespace

import pytest

from benchmarks.tools import repair_replay as rr


@pytest.fixture
def saved(tmp_path):
    task = {
        "id": "dev-a",
        "repo": "demo",
        "language": "python",
        "test": "pytest",
        "title": "issue",
    }
    run_id = "a" * 32
    state = tmp_path / "runs-state" / run_id
    state.mkdir(parents=True)
    inputs = {
        "repository": "demo",
        "description": "issue",
        "test_command": ["sh", "-c", "pytest"],
    }
    (state / "state.json").write_text(json.dumps({"inputs": inputs}))
    calls = [{"ok": False, "error": "Model provider returned HTTP 503. sensitive body"}]
    data = dict(inputs, run_id=run_id, status="failed", model_usage={"call_log": calls})
    history = tmp_path / "history"
    history.mkdir()
    (history / "record.json").write_text(json.dumps({"data": data}))
    (tmp_path / "results.jsonl").write_text(
        json.dumps({"task_id": "dev-a", "solved": False})
    )
    return tmp_path, task


def test_replays_provider_error_without_patch_folder(saved, monkeypatch):
    root, task = saved

    def baseline(*args, **kwargs):
        return SimpleNamespace(
            stdout="FAILED tests/test_x.py::test_x - AssertionError",
            stderr="",
            return_code=1,
            timed_out=False,
        )

    monkeypatch.setattr(rr, "clone_repository", lambda *a, **k: root)
    monkeypatch.setattr(rr, "run_in_sandbox", baseline)
    args = SimpleNamespace(
        run=root, cache=root, image="local", out=root / "fresh.jsonl", resume_from=None
    )
    rr.run_replay(
        args,
        [
            dict(
                task,
                parent_commit="abc",
                fix_commit="def",
                test_files=["tests/test_x.py"],
            )
        ],
    )
    row = json.loads(args.out.read_text())
    assert row["stage"] == "provider" and row["patches"] == 0 and not row["verified"]
    assert row["errors"] == ["http_503"] and "sensitive" not in args.out.read_text()
    with pytest.raises(FileExistsError):
        rr.run_replay(args, [task])


def test_reuse_skips_docker(saved, monkeypatch):
    root, task = saved
    prior = root / "old.jsonl"
    prior.write_text(
        json.dumps(
            {
                "task": "dev-a",
                "original": False,
                "replies": 1,
                "verified": False,
                "stage": "provider",
            }
        )
    )
    args = SimpleNamespace(run=root, out=root / "combined.jsonl", resume_from=prior)
    monkeypatch.setattr(rr, "replay", lambda *a: pytest.fail("repeated completed task"))
    rr.run_replay(args, [task])
    assert json.loads(args.out.read_text())["reused"] is True
    assert "reused" not in prior.read_text()


def test_missing_or_ambiguous_history_is_explicit(saved):
    root, task = saved
    history = root / "history" / "record.json"
    duplicate = history.with_name("duplicate.json")
    duplicate.write_bytes(history.read_bytes())
    with pytest.raises(ValueError, match="ambiguous"):
        rr.manifest(root, [task])
    history.unlink()
    duplicate.unlink()
    with pytest.raises(ValueError, match="Missing history"):
        rr.manifest(root, [task])


def test_same_repo_requires_exact_command_and_dev_membership(saved):
    root, task = saved
    with pytest.raises(ValueError, match="Unmatched"):
        rr.manifest(root, [dict(task, test="other")])
    with pytest.raises(ValueError, match="dev tasks"):
        rr.manifest(root, [])


@pytest.mark.parametrize(
    ("outcome", "verified"), [("PASSED", True), ("SKIPPED", False)]
)
def test_replay_checks_original_test_name(saved, monkeypatch, outcome, verified):
    from bugbot.execution.test_runner import TestResult

    root, task = saved
    (root / "app.py").write_text("value = 0\n")
    task.update(
        parent_commit="parent", fix_commit="fix", test_files=["tests/test_app.py"]
    )
    node = "tests/test_app.py::test_value"
    monkeypatch.setattr(rr, "clone_repository", lambda *a, **k: root)
    responses = iter(
        [
            TestResult((), 1, "FAILED " + node + " - AssertionError", "", 0.1, False),
            TestResult((), 0, node + " " + outcome + " [100%]", "", 0.1, False),
        ]
    )
    monkeypatch.setattr(rr, "run_in_sandbox", lambda *a, **k: next(responses))
    calls = [
        {"ok": False, "error": "Model output was truncated by the token limit."},
        {"ok": True, "content": json.dumps({"tool": "read", "path": "app.py"})},
        {
            "ok": True,
            "content": json.dumps(
                {
                    "tool": "edit",
                    "reason": "synthetic correction",
                    "edits": [
                        {"path": "app.py", "start": 1, "end": 1, "text": "value = 1"}
                    ],
                }
            ),
        },
    ]
    row = rr.replay(task, calls, SimpleNamespace(cache=root, image="local"), root)
    assert row["verified"] is verified
    assert row["errors"] == ["truncated"]
    assert row["stage"] == ("verified" if verified else "missing_pass")
    if not verified:
        assert (root / "app.py").read_text() == "value = 0\n"
