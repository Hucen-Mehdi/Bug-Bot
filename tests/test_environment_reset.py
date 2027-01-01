from types import SimpleNamespace

from bugbot.execution import environment_agent


def test_same_python_version_keeps_installed_packages():
    selected = []
    builder = SimpleNamespace(image="saved", version="3.14", select=selected.append)
    tools = environment_agent.Recovery(builder, SimpleNamespace(), None)
    tools.record = lambda *args: None
    _, message = tools.dispatch("```bash\nbb_python 3.14\n```")
    assert selected == [] and "kept" in message
    tools.dispatch("```bash\nbb_python 3.13\n```")
    assert selected == ["3.13"]
