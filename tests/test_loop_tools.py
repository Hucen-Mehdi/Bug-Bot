"""Offline production policy tests. No credentials or network."""
import os

import pytest

from bugbot import production as p
from bugbot.loop import agent


def test_compatibility():
    import simple_loop
    assert simple_loop is agent is p.loop


def make(tmp_path, role, diff=b""):
    run = p.Run(tmp_path, .20, lambda *_: pytest.fail("Unexpected model request"))
    (tmp_path/"test_src.py").write_bytes(b"assert True\n")
    return p.Tools(run, role, tmp_path, {"src.py": b"a=1\r\na=1\r\n"},
                   lambda _: pytest.fail("Unexpected test"), diff)


@pytest.mark.parametrize("phase", ["fixer", "reviewer", "reproducer"])
def test_scoped_actions(tmp_path, phase):
    tools = make(tmp_path, phase)
    for action in ("READ src.py 1 1", "TEST", "echo hi", "ACCEPT ok", block("a")+block("b")):
        assert tools.dispatch(action)[1].startswith("Rejected")
    assert not tools.edited


def block(script):
    return chr(96)*3+"bash\n"+script+"\n"+chr(96)*3


def test_review_must_inspect_changed_source(tmp_path, monkeypatch):
    tools = make(tmp_path, "reviewer", b"+++ b/src.py\n")
    monkeypatch.setattr(tools, "shell", lambda cmd: (0, "", {}, cmd))
    assert tools.dispatch(block("accept\nok"))[0] is None
    assert "a=1" in tools.dispatch(block("inspect"))[1]
    assert tools.dispatch(block("accept\nok"))[0] == "accept"


def test_review_rejection_never_exports(tmp_path, monkeypatch):
    repo = tmp_path/"clean"
    repo.mkdir()
    tree = {"a.py": b"a=1\n"}
    (repo/"a.py").write_bytes(tree["a.py"])
    run = p.Run(tmp_path, .2, lambda *_: pytest.fail())
    monkeypatch.setattr(run, "verify_candidate", lambda *_: (1, ""))
    def session(tools, evidence, limit):
        if tools.phase == "reviewer":
            tools.decision = "unrelated change"
            return "reject"
        if "unrelated change" in evidence:
            return "skip"
        tools.files["a.py"] = b"a=2\n"
        tools.edited = True
        return tools.check(tools)[0]
    monkeypatch.setattr(run, "session", session)
    run.fix(repo, tree, {"test_one"}, "", "report", "report")
    assert not run.info["solved"] and not (tmp_path/"verified.diff").exists()
    assert (repo/"a.py").read_bytes() == tree["a.py"]


def test_missing_green_blocks_review(tmp_path, monkeypatch):
    run = p.Run(tmp_path, .2, lambda *_: pytest.fail())
    monkeypatch.setattr(run, "test", lambda *_: (0, {"a": "PASSED"}, "ok"))
    count, error = run.verify_candidate(tmp_path, "", {"a", "b"}, "fake")
    assert not count and "b" in error


def test_truncation_discards_edit_and_stops(tmp_path):
    def fake(body, timeout):
        return dict(usage=dict(prompt_tokens=8, completion_tokens=4, total_tokens=12),
                    choices=[dict(message=dict(content="EDIT src.py 1 1\na=3"), finish_reason="length")])
    tools = make(tmp_path, "fixer")
    tools.run.money.transport = fake
    tools.dispatch("READ src.py 1 2")
    with pytest.raises(p.BugBotError, match="incomplete"):
        tools.run.session(tools, "report", 6)
    assert tools.run.calls == 2 and not tools.edited


def test_global_step_limit(tmp_path):
    tools = make(tmp_path, "reviewer")
    tools.run.turns = agent.MAX_STEPS
    with pytest.raises(p.BugBotError, match="limit"):
        tools.run.session(tools, "test", 6)


@pytest.mark.parametrize("bad", [
    "<tool_calls><list/><list/></tool_calls>", "<!DOCTYPE x><list/>",
    '<invoke name="LIST"><parameter name="path">.</parameter><parameter name="path">.</parameter></invoke>',
    '<read path="../outside" start="1" end="2"/>', '<run command="echo"/>',
    '<edit path="src.py" start="1" end="1" replacement="a=0"/>',
    "<list/> trailing text", "<list/><test/>", "<thinking>do not run</thinking>\nLIST",
])
def test_markup_cannot_bypass_dispatch(tmp_path, bad):
    tools = make(tmp_path, "reviewer")
    tools.dispatch("READ src.py 1 2")
    assert tools.dispatch(bad)[1].startswith("Rejected")
    assert not tools.edited


@pytest.mark.parametrize("name", ["test_src.py", "tests/a.py", ".github/workflows/build.yml",
                                  "setup.py", "pyproject.toml", "config.py", "ci/check.py", "../src.py"])
def test_atomic_rejection(tmp_path, monkeypatch, name):
    tools = make(tmp_path, "fixer")
    tools.source[name] = b"original"
    monkeypatch.setattr(tools, "shell", lambda _: (0, "", {"src.py":"eA==", name:"eA=="}, ""))
    assert "Protected" in tools.dispatch(block("echo x"))[1]
    assert not tools.edited and tools.files["src.py"] == b"a=1\r\na=1\r\n"


@pytest.mark.skipif(not os.getenv("BB_DOCKER_TEST"), reason="local Docker required")
def test_real_shell_isolation_and_protected_files(tmp_path):
    repo = tmp_path/"repo"
    repo.mkdir()
    (repo/"src.py").write_bytes(b"x=1\n")
    (repo/"test_src.py").write_text("assert True")
    (repo/"pyproject.toml").write_text("[project]")
    (repo/".github").mkdir()
    (repo/".github"/"ci.yml").write_text("steps: []")
    run = p.Run(tmp_path, .2, lambda *_: pytest.fail())
    tree = p.sources(repo)
    fixer = p.Tools(run, "fixer", repo, tree, lambda _: pytest.fail())
    for path in ["test_src.py", "pyproject.toml", ".github/ci.yml"]:
        result = fixer.dispatch(block("echo x=2 >src.py; echo bad >"+path))
        assert "Protected" in result[1] and not fixer.edited
    assert "Staged" in fixer.dispatch(block("echo x=3 >src.py"))[1]
    assert "x=3" in fixer.dispatch(block("cat src.py"))[1]
    reviewer = p.Tools(run, "reviewer", repo, tree, lambda _: pytest.fail())
    assert "x=1" in reviewer.dispatch(block("cat src.py"))[1]
    assert "Protected" in reviewer.dispatch(block("echo bad >src.py"))[1]
    assert (repo/"src.py").read_bytes() == b"x=1\n"
