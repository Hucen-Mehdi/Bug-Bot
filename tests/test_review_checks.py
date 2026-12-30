import json
import os
from types import SimpleNamespace

import pytest

from bugbot import production as p


@pytest.mark.parametrize("states", [
    ["FAILED"], ["PASSED", "PASSED"], ["PASSED", "FAILED", "FAILED"],
    ["PASSED", "FAILED", "PASSED", "PASSED"], ["PASSED", "ERROR"],
    ["PASSED", "FAILED", "PASSED", "DIFFERENT"]])
def test_unconfirmed_rejection_not_required(tmp_path, states, monkeypatch):
    run = p.Run(tmp_path, .2, lambda *_: pytest.fail())
    values = iter(states)
    def check(*_):
        state = next(values)
        actual = "FAILED" if state == "DIFFERENT" else state
        return int(actual != "PASSED"), {p.TEST+"::test_regression":actual}, "E   "+state
    monkeypatch.setattr(run, "run_review_test", check)
    tools = SimpleNamespace(probe="def test_regression(): assert len('a') == 1")
    assert run.confirm_rejection(None, None, tools, "changed")[0] is None
    assert not run.review_checks


@pytest.mark.skipif(not os.getenv("BB_DOCKER_TEST"), reason="requires offline image")
def test_fake_model_review_and_resume(tmp_path):
    repo = tmp_path/"source"
    repo.mkdir()
    (repo/"calc.py").write_bytes(b"def twice(n):\n    return abs(n)*2\n")
    (repo/"test_calc.py").write_text("from calc import twice\ndef test_zero(): assert twice(0)==0")
    (repo/"other.py").write_text("value = 47")
    code = "from calc import twice\ndef test_regression(): assert twice(-2) == -4"
    counter = "from calc import twice\ndef test_regression(): assert twice(2) == 4"
    commands = iter([
        "cat other.py; sed -i 's/abs(n)/-abs(n)/' calc.py; bb_verify",
        "bb_reject 'unsupported'",
        "cat >test_bugbot_issue.py <<'PY'\n"+counter+"\nPY\nbb_reject 'positive numbers'",
        "grep -q -- '-abs(n)' calc.py; sed -i 's/-abs(n)/-abs(n + 0)/' calc.py; bb_verify",
        "sed -i 's/-abs(n)/n/' calc.py; bb_verify",
        "bb_inspect", "bb_accept 'both signs checked'"])
    prompts = []
    def fake(body, timeout):
        prompts.append(json.loads(json.dumps(body["messages"])))
        fence = chr(96)*3
        text = fence+"bash\n"+next(commands)+"\n"+fence
        return dict(usage=dict(prompt_tokens=100, completion_tokens=30, total_tokens=130),
                    choices=[dict(message=dict(content=text), finish_reason="stop")])
    run = p.Run(tmp_path, .20, fake)
    run.cfg = p.python_env.plan(repo)
    run.fix(repo, p.sources(repo), {"test_calc.py::test_zero"}, code, "example", "example")
    assert run.info["solved"]
    assert "same block" in prompts[2][-1]["content"]
    prompt = prompts[3][-1]["content"]
    assert all(x in prompt for x in (counter, "positive numbers", "-abs(n)", "other.py", "value = 47", "assert -4 == 4"))
    assert "Required review check 1 failed" in prompts[4][-1]["content"]
    assert len(list(tmp_path.glob("counterexample-*.log"))) == 4
    assert len(list(tmp_path.glob("required-1-*.log"))) == 2
    assert (tmp_path/"required-review-1.py").read_text().strip() == counter
    assert b"return n*2" in (tmp_path/"verified.diff").read_bytes()
    assert not (repo/p.TEST).exists()
