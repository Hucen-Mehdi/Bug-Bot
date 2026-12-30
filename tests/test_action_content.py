import pytest

from bugbot.loop.actions import action_content, command
from bugbot import production

FENCE = chr(96)*3
BLOCK = FENCE+"bash\ncat demo.py\n"+FENCE


@pytest.mark.parametrize("prefix", [
    "<thinking>note", "notes", "<thinking>note</thinking> trailing",
    "<thinking>"+BLOCK+"</thinking>", "<thinking><thinking>x</thinking>",
    "<system_reminder>note</system_reminder>", "<thinking></thinking>"+BLOCK])
def test_ambiguous_content_remains_rejected(prefix):
    with pytest.raises(ValueError):
        command(action_content(prefix+"\n"+BLOCK))


def test_fixer_dispatches_the_single_original_block_only(tmp_path, monkeypatch):
    responses = iter(["<thinking>note</thinking>\n\n"+BLOCK, BLOCK])
    def fake(body, timeout):
        assert "note" not in str(body["messages"])
        return dict(usage=dict(prompt_tokens=80, completion_tokens=20, total_tokens=100),
                    choices=[dict(message=dict(content=next(responses)), finish_reason="stop")])
    run = production.Run(tmp_path, .20, fake)
    tools = production.Tools(run, "fixer", tmp_path, {}, None)
    seen = []
    def shell(script):
        seen.append(script)
        return 0, "x=1", {}, ""
    monkeypatch.setattr(tools, "shell", shell)
    assert run.session(tools, "demo", 2) == "steps"
    assert seen == ["cat demo.py"]*2
    assert (tmp_path/"reply-1.txt").read_text() == BLOCK
