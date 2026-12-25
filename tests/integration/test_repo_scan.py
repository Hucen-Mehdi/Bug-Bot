import json
import os
import shutil
import subprocess
import sys

import pytest


@pytest.mark.parametrize(("language", "image", "files", "expected"), [
    ("python", "python:3.12-slim", {
        "requirements.txt": "",
        "test_math.py": "def test_functional_bug():\n    assert 1 + 1 == 3\n",
    }, "test_math.py::test_functional_bug"),
    ("javascript", "node:20-slim", {
        "package.json": '{"name":"scan-fixture","version":"1.0.0"}',
        "package-lock.json": '{"name":"scan-fixture","version":"1.0.0","lockfileVersion":3,"packages":{"":{"name":"scan-fixture","version":"1.0.0"}}}',
        "math.test.js": (
            "const test = require('node:test'); const assert = require('node:assert/strict');\n"
            "test('functional bug', () => assert.equal(1 + 1, 3));\n"
        ),
    }, "functional bug"),
    ("go", "golang:1.22", {
        "go.mod": "module example.org/scanfixture\n\ngo 1.22\n",
        "math_test.go": (
            'package scanfixture\nimport "testing"\n'
            'func TestFunctionalBug(t *testing.T) { if 1+1 != 3 { t.Fatal("wrong result") } }\n'
        ),
    }, "TestFunctionalBug"),
])
def test_scan_discovers_failure_from_repo_link_without_model(tmp_path, language, image, files, expected):
    if not shutil.which("docker"):
        pytest.skip("Docker CLI is not installed")
    available = subprocess.run(
        ["docker", "image", "inspect", image], stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, timeout=10,
    )
    if available.returncode != 0:
        pytest.skip(f"Docker fixture image unavailable: {image}")
    repo = tmp_path / "source"
    repo.mkdir()
    for name, content in files.items():
        (repo / name).write_text(content, encoding="utf-8")
    for args in (("init", "-q"), ("add", "."), ("-c", "user.name=Fixture", "-c",
                 "user.email=fixture@example.invalid", "commit", "-qm", "fixture")):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, timeout=15)
    env = dict(os.environ, BUGBOT_MODEL_PROVIDER="fake", NVIDIA_API_KEY="")
    completed = subprocess.run(
        [sys.executable, "-m", "bugbot", "scan", str(repo), "--timeout", "210"],
        capture_output=True, text=True, env=env, timeout=240,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["model_requests"] == 0
    item, = payload["results"]
    assert (item["language"], item["status"]) == (language, "reproduced")
    assert any(name.split("::")[-1] == expected or name == expected for name in item["tests"])
    assert len(item["fingerprint"]) == 64
