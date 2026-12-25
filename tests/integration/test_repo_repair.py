import json
import os
import shutil
import subprocess
import sys

import pytest

FIXTURES = [
    ("python", "python:3.12-slim", "calc.py", {
        "requirements.txt": "",
        "calc.py": "def add(a, b):\n    return a - b\n",
        "test_calc.py": "from calc import add\n\ndef test_add():\n    assert add(2, 3) == 5\n",
    }, "test_calc.py::test_add"),
    ("javascript", "node:20-slim", "calc.js", {
        "package.json": '{"name":"repair-fixture","version":"1.0.0"}',
        "package-lock.json": '{"name":"repair-fixture","version":"1.0.0","lockfileVersion":3,"packages":{"":{"name":"repair-fixture","version":"1.0.0"}}}',
        "calc.js": "exports.add = (a, b) => a - b;\n",
        "calc.test.js": (
            "const test = require('node:test'); const assert = require('node:assert/strict');\n"
            "const {add} = require('./calc.js');\n"
            "test('adds two numbers', () => assert.equal(add(2, 3), 5));\n"
        ),
    }, "adds two numbers"),
    ("go", "golang:1.22", "calc.go", {
        "go.mod": "module example.org/repairfixture\n\ngo 1.22\n",
        "calc.go": "package repairfixture\nfunc add(a, b int) int { return a - b }\n",
        "calc_test.go": (
            'package repairfixture\nimport "testing"\n'
            'func TestAdd(t *testing.T) { if add(2,3) != 5 { t.Fatal("incorrect sum") } }\n'
        ),
    }, "example.org/repairfixture::TestAdd"),
]


@pytest.mark.parametrize(("language", "image", "source", "files", "expected"), FIXTURES)
def test_repo_link_discovers_and_repairs_with_scripted_model(tmp_path, language, image, source, files, expected):
    if not shutil.which("docker"):
        pytest.skip("Docker CLI is not installed")
    available = subprocess.run(
        ["docker", "image", "inspect", image], stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, timeout=10,
    )
    if available.returncode != 0:
        pytest.skip(f"Docker fixture image unavailable: {image}")
    repo = tmp_path / "upstream"
    repo.mkdir()
    for name, content in files.items():
        (repo / name).write_bytes(content.encode())
    for args in (("init", "-q"), ("add", "."), ("-c", "user.name=Fixture", "-c",
                 "user.email=fixture@example.invalid", "commit", "-qm", "fixture")):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, timeout=15)
    replies = tmp_path / "scripted-model"
    replies.write_text(
        json.dumps({"root_cause": "uses subtraction", "affected_files": [source],
                    "explanation": "addition computes a difference", "proposed_fix": "use addition"})
        + "\n---BUGBOT---\n"
        + json.dumps({"edits": [{"path": source, "old": "a - b", "new": "a + b"}]}),
        encoding="utf-8",
    )
    env = dict(os.environ, BUGBOT_MODEL_PROVIDER="fake", NVIDIA_API_KEY="",
               BUGBOT_FAKE_RESPONSE_FILE=str(replies), BUGBOT_MAX_COST_USD="2",
               BUGBOT_WORKSPACE_ROOT=str(tmp_path / "work"))
    result = subprocess.run(
        [sys.executable, "-m", "bugbot", "repair", str(repo)], env=env,
        capture_output=True, text=True, timeout=420,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    assert payload["status"] == "verified"
    assert payload["model_requests"] == 2
    assert payload["budget_usd"] == 2
    scan, = payload["discovery"]
    assert (scan["language"], scan["status"]) == (language, "reproduced")
    repair = scan["repair"]
    assert repair["verified_tests"] == [expected]
    assert repair["model_usage"]["cost_usd"] == 0
    assert repair["model_usage"]["cap_usd"] == 2
    assert f"diff --git a/{source} b/{source}" in repair["diff"]
    assert "a - b" in (repo / source).read_text()
    for name, content in files.items():
        if name != source:
            assert subprocess.check_output(
                ["git", "-C", payload["workspace"], "diff", "--", name], timeout=10
            ) == b"", content
