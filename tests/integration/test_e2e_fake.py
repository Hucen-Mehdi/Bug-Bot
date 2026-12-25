import json
import os
import shutil
import subprocess
import sys

import pytest


def run_git(repo, *args):
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)


@pytest.mark.parametrize("recovery", ["none", "malformed", "repeat"])
def test_fake_provider_fixes_add(tmp_path, recovery):
    if not shutil.which("docker"):
        pytest.skip("Docker CLI is not installed")
    try:
        docker = subprocess.run(
            ["docker", "info"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10
        )
    except subprocess.TimeoutExpired:
        pytest.skip("Docker daemon did not respond")
    if docker.returncode != 0:
        pytest.skip("Docker is not available")
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    (repo / "test_calc.py").write_text("import unittest\nfrom calc import add\n\n\nclass TestAdd(unittest.TestCase):\n    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n")
    run_git(repo, "init")
    run_git(repo, "config", "user.email", "test@example.com")
    run_git(repo, "config", "user.name", "Test")
    run_git(repo, "add", ".")
    run_git(repo, "commit", "-m", "fixture")
    diagnosis = {"root_cause": "add subtracts instead of adding", "affected_files": ["calc.py"], "explanation": "add returns a - b, so add(2, 3) is -1 instead of 5.", "proposed_fix": "Change return a - b to return a + b in calc.py."}
    diff = json.dumps({"edits": [{"path": "calc.py", "old": "    return a - b", "new": "    return a + b"}]})
    fake_file = tmp_path / "fake_response.txt"
    replies = [json.dumps(diagnosis)]
    if recovery == "malformed":
        replies.append(
            "FILE: calc.py\n<<<<<<< SEARCH\n    return a - b\n=======\n"
            "    return 0\n>>>>>>> REPLACE\nFILE: calc.py\n<<<<<<< SEARCH\n    return 0"
        )
    wrong = json.dumps({"edits": [
        {"path": "calc.py", "old": "    return a - b", "new": "    return a * b"},
    ]})
    if recovery == "malformed":
        replies.append(wrong)
    elif recovery == "repeat":
        replies.extend([wrong, wrong])
    if recovery == "repeat":
        distinct = json.loads(diff)
        distinct["hypothesis"] = {
            "cause": "The trial multiplication produces six for inputs two and three, so it violates the sum contract.",
            "traceback_quote": "AssertionError: 6 != 5",
            "source_path": "calc.py",
            "source_quote": "return a - b",
        }
        replies.append(json.dumps(distinct))
    else:
        replies.append(diff)
    fake_file.write_text("\n---BUGBOT---\n".join(replies), encoding="utf-8")
    env = os.environ.copy()
    env.pop("NVIDIA_MODEL", None)
    env.pop("NVIDIA_API_KEY", None)
    env["BUGBOT_MAX_ATTEMPTS"] = "3"
    env.update({"BUGBOT_MODEL_PROVIDER": "fake", "BUGBOT_FAKE_RESPONSE_FILE": str(fake_file), "BUGBOT_WORKSPACE_ROOT": str(tmp_path / "ws")})
    result = subprocess.run([sys.executable, "-m", "bugbot.cli", "run", str(repo), "add is wrong", "--test-command", "python3 -m unittest -v", "--expected-failure", "AssertionError", "--image", "python:3.12-slim"], capture_output=True, text=True, env=env, timeout=300)
    assert result.returncode == 0, result.stdout + result.stderr
    data = json.loads(result.stdout)
    assert data["status"] == "completed"
    assert data["attempts"] == (1 if recovery == "none" else 3), data
    if recovery != "none":
        from pathlib import Path

        events = [
            json.loads(line)
            for line in (tmp_path / "ws" / "runs-state" / data["run_id"] / "events.jsonl")
            .read_text(encoding="utf-8").splitlines()
        ]
        expected = "incomplete_block" if recovery == "malformed" else "RepeatedEditError"
        assert any(event["kind"] == "edit_rejected"
                   and event["data"]["cause"] == expected for event in events)
        assert sum(event["kind"] == "verification_rejected" for event in events) == 1
        assert "return a + b" in (Path(data["workspace"]) / "calc.py").read_text()

def test_prepare_uses_disposable_source_and_keeps_installed_dependencies(tmp_path):
    from uuid import uuid4

    from bugbot.execution.sandbox import (
        prepare_image,
        remove_prepared_image,
        run_in_sandbox,
    )

    if not shutil.which("docker"):
        pytest.skip("Docker CLI is not installed")
    try:
        docker = subprocess.run(
            ["docker", "info"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10
        )
    except subprocess.TimeoutExpired:
        pytest.skip("Docker daemon did not respond")
    if docker.returncode != 0:
        pytest.skip("Docker is not available")
    (tmp_path / "app.py").write_text("print('source')\n")
    (tmp_path / ".env").write_text("synthetic=secret\n")
    tag = f"bugbot-prepare-test-{uuid4().hex}"
    try:
        prepare_image(
            "python:3.12-slim",
            "test -f app.py && test ! -e .env && touch only-on-copy && touch /opt/prepared",
            tag, repository=tmp_path,
        )
        assert not (tmp_path / "only-on-copy").exists()
        result = run_in_sandbox(
            tag, ["sh", "-ec", "test -f /opt/prepared && test -f app.py && test ! -e .env"],
            tmp_path,
        )
        assert result.passed, result.stderr
    finally:
        remove_prepared_image(tag)
