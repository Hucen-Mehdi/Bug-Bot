"""Offline Docker fixtures. All code and scripted edits are synthetic."""

import os
import subprocess

import pytest

from bugbot.repository.scan import cached_images, scan_repository

pytestmark = pytest.mark.skipif(
    os.getenv("BUGBOT_DOCKER_TESTS") != "1", reason="needs local Linux containers"
)
CASES = {
    "python": {
        "requirements.txt": "",
        "maths.py": "def add(a, b):\n    return a - b\n",
        "test_maths.py": "from maths import add\ndef test_add(): assert add(9, 3) == 12\n",
    },
    "javascript": {
        "package.json": "{}",
        "maths.js": "exports.add = (a, b) => a - b;\n",
        "maths.test.js": (
            "const test = require('node:test');\n"
            "const assert = require('node:assert/strict');\n"
            "test('adds', () => assert.equal(require('./maths').add(9, 3), 12));\n"
        ),
    },
    "go": {
        "go.mod": "module example.org/mathdemo\n\ngo 1.22\n",
        "maths.go": "package maths\nfunc Add(a, b int) int { return a - b }\n",
        "maths_test.go": (
            'package maths\nimport "testing"\n'
            'func TestAdd(t *testing.T) { if Add(9, 3) != 12 { t.Error("sum") } }\n'
        ),
    },
}


@pytest.fixture(params=CASES)
def repo(request, tmp_path, monkeypatch):
    monkeypatch.setenv("BUGBOT_MODEL_PROVIDER", "fake")
    root = tmp_path / "fixture"
    root.mkdir()
    for path, text in CASES[request.param].items():
        (root / path).write_bytes(text.encode())
    for cmd in (
        ["init", "-q"],
        ["add", "."],
        [
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=f@example.org",
            "commit",
            "-qm",
            "synthetic example",
        ],
    ):
        subprocess.run(["git", *cmd], cwd=root, check=True, capture_output=True)
    return request.param, root, cached_images(os.environ.get("BUGBOT_PYTEST_IMAGE"))


def test_scan_without_network_or_model(repo):
    language, root, images = repo
    scan = scan_repository(str(root), local_images=images)
    assert scan["model_requests"] == 0
    (result,) = scan["results"]
    assert result["status"] == "reproduced", result
    assert result["language"] == language
    assert result["tests"]


def test_autonomous_repair(repo, tmp_path):
    import json

    from bugbot.core.config import Settings
    from bugbot.core.repo_repair import repair_repository, resume_repair

    language, root, images = repo
    (path,) = [p for p in CASES[language] if p.startswith("maths.") and "test" not in p]
    original = (root / path).read_bytes()
    lines = original.decode().splitlines()
    number = len(lines)
    script = tmp_path / "responses.txt"
    calls = [
        {"tool": "read", "path": path},
        {
            "tool": "edit",
            "reason": "fixture arithmetic",
            "edits": [
                {
                    "path": path,
                    "start": number,
                    "end": number,
                    "text": lines[-1].replace("a - b", "a + b"),
                }
            ],
        },
    ]
    script.write_text("\n---BUGBOT---\n".join(map(json.dumps, calls)))
    settings = Settings(
        "fake",
        "fake",
        "",
        "https://example.org",
        2,
        2,
        30,
        tmp_path / "runs",
        "INFO",
        fake_response_file=str(script),
    )
    report = repair_repository(str(root), settings, local_images=images)
    assert report["status"] == "verified", report
    assert report["runtime"]["status"] == "ok", report["runtime"]
    assert report["requests"] == 2 and report["candidates"] == 1
    assert (root / path).read_bytes() == original
    subprocess.run(["git", "apply", "--check", report["patch"]], cwd=root, check=True)
    assert resume_repair(report["run_id"], settings) == report
