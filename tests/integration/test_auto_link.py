import json
import shutil
import subprocess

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
def test_only_url(tmp_path, monkeypatch, capsys, language, image, source, files, expected):
    import openmo_stream
    from bugbot.cli import main
    from bugbot.repository.adapters import ADAPTERS
    if language == "python":
        image = "bugbot-recovery-python:pytest-9.2"
        monkeypatch.setitem(ADAPTERS[language],"image",image)
    if not shutil.which("docker") or subprocess.run(
            ["docker","image","inspect",image],capture_output=True).returncode:
        pytest.skip("Offline Docker fixture unavailable")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "0")
    root = tmp_path / "origin"
    root.mkdir()
    for name, text in files.items():
        (root/name).write_bytes(text.encode())
    for args in (["init","-q"], ["add","."], ["-c","user.name=Test","-c",
            "user.email=test@example.invalid","commit","-qm","fixture"]):
        subprocess.run(["git",*args],cwd=root,capture_output=True,check=True)
    url = "https://github.com/example/repo"
    for k,v in dict(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="url."+root.as_uri()+".insteadOf",
                    GIT_CONFIG_VALUE_0=url, GIT_ALLOW_PROTOCOL="file",
                    BUGBOT_WORKSPACE_ROOT=str(tmp_path/"runs"), BUGBOT_OFFLINE_SETUP="1",
                    OPENMO_API_KEY="offline", BUGBOT_MAX_COST_USD=".20").items():
        monkeypatch.setenv(k,v)
    monkeypatch.chdir(tmp_path)
    ticks = []
    def fake(payload, timeout):
        assert payload["reasoning_effort"] == "high"
        ticks.append(1)
        answer = ('{"tools":[]}' if len(ticks)==1 else
                  "```bash\nsed -i 's/a - b/a + b/' "+source+"\n```" if len(ticks)==2 else "DONE")
        return dict(usage=dict(prompt_tokens=100,completion_tokens=30,total_tokens=130),
                    choices=[dict(message=dict(content=answer),finish_reason="stop")])
    monkeypatch.setattr(openmo_stream, "send", fake)
    rc=main(["auto",url])
    captured=capsys.readouterr()
    assert rc==0,captured.out+captured.err
    result=json.loads(captured.out)
    assert result["status"]=="verified" and result["model_requests"] in (2,3)
    row,=result["discovery"]
    assert row["tests"]==[expected] and row["repair"]["changed"]==[source]
    assert "a + b" in open(row["repair"]["patch"]).read()
    assert "a - b" in (root/source).read_text()
