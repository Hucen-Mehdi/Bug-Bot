"""Offline production policy tests. No credentials or network."""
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
    for action in ["READ ../outside 1 1", "READ /etc/passwd 1 5", "RUN shell",
                   "EDIT src.py 1 1\na=2", "EDIT test_src.py 1 1\npass", "ACCEPT ok"]:
        assert tools.dispatch(action)[1].startswith("Rejected")
    assert "a=1" in tools.dispatch("READ src.py 1 2")[1]
    tools.dispatch("EDIT src.py 2 2\na=2")
    expected = b"a=1\r\na=2\r\n" if phase == "fixer" else tools.source["src.py"]
    assert tools.files["src.py"] == expected
    assert tools.files["test_src.py"] == b"assert True\n"
    assert tools.dispatch("EDIT src.py 2 2\na=3")[1].startswith("Rejected")


def test_review_must_inspect_changed_source(tmp_path):
    tools = make(tmp_path, "reviewer", b"+++ b/src.py\n")
    tools.dispatch("READ test_src.py 1 1")
    assert tools.dispatch("ACCEPT ok")[0] is None
    tools.dispatch("READ src.py 1 2")
    assert tools.dispatch("ACCEPT ok")[0] == "accept"


def test_review_rejection_never_exports(tmp_path, monkeypatch):
    repo = tmp_path/"clean"
    repo.mkdir()
    tree = {"a.py": b"a=1\n"}
    (repo/"a.py").write_bytes(tree["a.py"])
    run = p.Run(tmp_path, .2, lambda *_: pytest.fail())
    monkeypatch.setattr(run, "verify_candidate", lambda *_: (1, ""))
    def session(tools, evidence, limit):
        if tools.phase == "reviewer":
            return tools.dispatch("REJECT unrelated change")[0]
        if "unrelated change" in evidence:
            return "skip"
        tools.dispatch("READ a.py 1 1")
        tools.dispatch("EDIT a.py 1 1\na=2")
        return tools.dispatch("TEST")[0]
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
