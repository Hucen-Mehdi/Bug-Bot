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
        p.checked_diff({"tests/test_a.py": b"pass\n"}, {"tests/test_a.py": b"x=2\n"}, [])
    with pytest.raises(ValueError):
        p.checked_diff({"a.py": b"pass\n"}, {"a.py": b"pass\n"}, [])


def test_guard(tmp_path):
    run = p.Run(tmp_path, .000001, lambda *_: pytest.fail())
    tools = p.Tools(run, "fixer", tmp_path, {}, lambda _: pytest.fail())
    with pytest.raises(p.BugBotError, match="cost_guard"):
        run.session(tools, "test", 4)


@pytest.mark.skipif(not os.getenv("BB_DOCKER_TEST"), reason="requires local image")
def test_docker_recovery(tmp_path, monkeypatch):
    repo = tmp_path/"repo"
    repo.mkdir()
    src = "def twice(n):\n    return abs(n)*2\n"
    (repo/"calc.py").write_bytes(src.encode())
    (repo/"test_calc.py").write_bytes(b"from calc import twice\ndef test_pos(): assert twice(2)==4\n")
    monkeypatch.setattr(p.issue_gate, "blocked", lambda *_: "")
    monkeypatch.setattr(p, "issues", lambda slug: [(1, 23, "twice loses negative sign")])
    probe = "from calc import twice\ndef test_regression(): assert twice(-2)==-4"
    bad = "sed -i 's/abs(n)/-abs(n)/' calc.py"
    read = "cat calc.py"
    fence = chr(96)*3
    commands = ["grep twice calc.py", "cat > test_bugbot_issue.py <<'PY'\n"+probe+"\nPY", "bb_verify",
                read, bad, "bb_verify", read, bad, "bb_verify",
                read, "sed -i 's/abs(n)/n/' calc.py", "bb_verify",
                "bb_inspect", "bb_accept 'consistent with both signs'"]
    sequence = [fence+"bash\n"+cmd+"\n"+fence for cmd in commands]
    replies = iter(sequence)
    histories = []
    def fake(payload, timeout):
        assert payload["reasoning_effort"] == "high"
        assert "response_format" not in payload
        histories.append(json.loads(json.dumps(payload["messages"])))
        return dict(usage=dict(prompt_tokens=100, completion_tokens=30, total_tokens=130),
                    choices=[dict(message=dict(content=next(replies)), finish_reason="stop")])
    run = p.Run(tmp_path, .20, fake)
    run.repair(repo, "org/calc")
    assert run.info["solved"] and run.calls == len(sequence)
    assert "test_pos" in (tmp_path/"rejection-1.txt").read_text()
    assert "Duplicate rejected" in histories[9][-1]["content"]
    assert all(len(histories[i]) == 2 for i in (0, 3, 12))
    assert len({histories[i][0]["content"] for i in (0, 3, 12)}) == 3
    assert run.tokens == 130*len(sequence) and 0 < run.money.spent <= run.money.cap
    assert (repo/"calc.py").read_text() == src and not (repo/p.TEST).exists()
    assert (tmp_path/"verified.diff").exists()


def test_batch_limits_include_holds(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(p.loop, "must", lambda *_: "offline")
    monkeypatch.setattr(p, "usage", lambda: (1.5, 0.0))
    def blocked(*args, **kwargs):
        raise p.BugBotError("offline")
    monkeypatch.setattr(p, "clone_repository", blocked)
    caps = []
    original = p.Run
    def fake(folder, cap):
        run = original(folder, cap, lambda *_: pytest.fail())
        caps.append(run.money.cap)
        run.money.spent = run.money.held = run.money.cap
        return run
    monkeypatch.setattr(p, "Run", fake)
    p.batch(["https://github.com/org/demo"]*2, total_cap=.30)
    assert caps[0] == 200_000_000 and 99_999_999 <= caps[1] <= 100_000_000
    assert sum(caps) <= 300_000_000
