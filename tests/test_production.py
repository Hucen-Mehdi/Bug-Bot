import json
import os

import pytest

from bugbot import production as p


def test_rank(monkeypatch):
    monkeypatch.setattr(p, "fetch", lambda url: [
        dict(number=4, title="Wrong output", body=">>> expected", labels=[]),
        dict(number=2, title="Feature request", body=">>> expected", labels=[]),
        dict(pull_request={})])
    assert [i for _, i, _ in p.issues("org/lib")] == [4]


@pytest.mark.parametrize("code", ["import os\ndef test_regression(): assert os.getcwd()",
                                  "def test_regression(): pass", "def test_regression(): assert False"])
def test_bad_probe(code):
    with pytest.raises(ValueError):
        p.regression(code)


def test_no_tests_or_duplicates():
    with pytest.raises(p.BugBotError):
        p.patch({"tests/test_a.py": b"pass\n"},
                [dict(path="tests/test_a.py", old="pass", new="x=2")], [])
    with pytest.raises(ValueError):
        p.patch({"a.py": b"pass\npass\n"}, [dict(path="a.py", old="pass", new="x=2")], [])


def test_guard(tmp_path):
    with pytest.raises(p.BugBotError):
        p.Run(tmp_path, .000001, lambda *_: pytest.fail()).ask(p.FIX, "test")


@pytest.mark.skipif(not os.getenv("BB_DOCKER_TEST"), reason="requires local image")
def test_docker_recovery(tmp_path, monkeypatch):
    repo = tmp_path/"repo"
    repo.mkdir()
    src = "def twice(n):\n    return abs(n)*2\n"
    (repo/"calc.py").write_bytes(src.encode())
    (repo/"test_calc.py").write_bytes(b"from calc import twice\ndef test_pos(): assert twice(2)==4\n")
    monkeypatch.setattr(p, "issues", lambda slug: [(1, 23, "twice loses negative sign")])
    probe = "from calc import twice\ndef test_regression(): assert twice(-2)==-4"
    def fix(new):
        return dict(edits=[dict(path="calc.py", old="abs(n)*2", new=new)])
    replies = iter([dict(code=probe), fix("-abs(n)*2"), fix("-abs(n)*2"), fix("n*2"), dict(accept=True)])
    def fake(payload, timeout):
        assert payload["reasoning_effort"] == "high"
        return dict(usage=dict(prompt_tokens=100, completion_tokens=30, total_tokens=130),
                    choices=[dict(message=dict(content=json.dumps(next(replies))), finish_reason="stop")])
    run = p.Run(tmp_path, .20, fake)
    run.repair(repo, "org/calc")
    assert run.info["solved"] and run.calls == 5
    assert "test_pos" in (tmp_path/"context-2.txt").read_text()
    assert (repo/"calc.py").read_text() == src and not (repo/p.TEST).exists()
    assert (tmp_path/"verified.diff").exists()
