import pytest

from bugbot import production
from bugbot.loop.tools import feedback, workspace_facts


def test_facts_require_real_locations():
    cfg = {"modules": ["example"]}
    src = {"src/example/__init__.py": b"", "src/example/item.py": b"def run():\n    raise ValueError('invalid element type')"}
    facts = workspace_facts(cfg, src, "ValueError: invalid element type\nRuntimeError: nonexistent message")
    assert "src/example/__init__.py" in facts and "src/example/item.py:2" in facts
    assert "nonexistent" not in facts


def test_standalone_preferred(monkeypatch):
    monkeypatch.setattr(production, "fetch", lambda url: [
        dict(number=3, title="unexpected error", body="Traceback: intermittent failure", labels=[]),
        dict(number=1, title="wrong result", body="import demo\nassert demo.f() == 4", labels=[])])
    assert production.issues("org/pkg")[0][1] == 1


@pytest.mark.parametrize("text, hint", [("ModuleNotFoundError: no example_pkg", "demo"),
                                       ("fatal: not a git repository", "initial working directory")])
def test_failed_lookup_feedback(text, hint):
    assert hint in feedback(text, {"modules": ["demo"]})


def test_invalid_reply_not_repeated_and_probe_reminder(tmp_path, monkeypatch):
    history = []
    def fake(body, timeout):
        history.append(body["messages"][-1]["content"])
        assert all("discard this reply" not in msg["content"] for msg in body["messages"])
        return dict(usage=dict(prompt_tokens=80, completion_tokens=20, total_tokens=100),
                    choices=[dict(message=dict(content="discard this reply"), finish_reason="stop")])
    run = production.Run(tmp_path, .20, fake)
    tools = production.Tools(run, "reproducer", tmp_path, {}, None)
    with pytest.raises(production.BugBotError, match="no_progress"):
        run.session(tools, "report", 20)
    assert "No probe yet" in history[3]
    assert len(history) == 6
