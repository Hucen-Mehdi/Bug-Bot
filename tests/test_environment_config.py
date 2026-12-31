import json
import os
from types import SimpleNamespace

import pytest

from bugbot import production
from bugbot.core.errors import BugBotError
from bugbot.execution import environment_agent, python_env


@pytest.fixture
def repo(tmp_path):
    (tmp_path/"tests").mkdir()
    return tmp_path


def test_agent_can_correct_gate_settings(repo):
    builder = SimpleNamespace(cfg=python_env.default_config(), image=None)
    run = SimpleNamespace(folder=repo, money=SimpleNamespace(spent=0))
    tools = environment_agent.Recovery(builder, run, repo)
    reply = '```bash\nbb_config {"modules":["custom_components.demo"],"targets":["tests"]}\n```'
    state, message = tools.dispatch(reply)
    assert state is None and "updated" in message
    assert builder.cfg["modules"] == ["custom_components.demo"]
    assert builder.cfg["targets"] == ["tests"]


@pytest.mark.parametrize("text", [
    "not json", "[]", "{}", '{"env":{}}', '{"modules":[]}', '{"modules":["tests"]}',
    '{"targets":["../x"]}', '{"targets":["--deselect"]}', '{"targets":["missing"]}',
    '{"targets":"tests"}', '{"runner":"sh"}',
])
def test_unsafe_gate_settings_are_rejected(repo, text):
    with pytest.raises(ValueError):
        environment_agent.gate_config(repo, text)


def test_invalid_update_leaves_existing_settings(repo):
    cfg = python_env.default_config()
    builder = SimpleNamespace(cfg=cfg, image=None)
    run = SimpleNamespace(folder=repo, money=SimpleNamespace(spent=0))
    tools = environment_agent.Recovery(builder, run, repo)
    fence = chr(96)*3
    state, message = tools.dispatch(fence+'bash\nbb_config {"modules":["demo"],"targets":["../missing"]}\n'+fence)
    assert state is None and "path" in message
    assert cfg == python_env.default_config()
    assert json.loads((repo/"environment-journal.jsonl").read_text())["status"] == "config_rejected"


def test_planning_failure_without_model_calls(repo, monkeypatch):
    (repo/"tox.ini").write_text("bad ini\n")
    run = production.Run(repo.parent, .15, lambda *_: pytest.fail("unexpected request"))
    run.deterministic_only = True
    monkeypatch.setattr(run, "eligible", lambda: iter([(1, 1, "fake")]))
    monkeypatch.setattr(environment_agent, "recover", lambda *_: pytest.fail("unexpected recovery"))
    with pytest.raises(BugBotError, match="Planning failed: MissingSectionHeaderError"):
        run.repair(repo, "example/demo")
    assert run.calls == 0


@pytest.mark.skipif(not os.getenv("BB_DOCKER_TEST"), reason="requires local Docker image")
def test_bad_ci_recovers_with_offline_gate(tmp_path, monkeypatch):
    monkeypatch.setenv("BUGBOT_OFFLINE_SETUP", "1")
    source = tmp_path/"project"
    workflow = source/".github/workflows/test.yml"
    workflow.parent.mkdir(parents=True)
    workflow.write_text("  run: python -m pytest tests "+chr(92)+"\n")
    (source/"demo.py").write_text("count = 3\n")
    (source/"test_demo.py").write_text("import unittest, demo\nclass Example(unittest.TestCase):\n"
                                       "    def test_count(self): self.assertEqual(demo.count, 3)\n")
    with pytest.raises(ValueError, match="No escaped character"):
        python_env.plan(source)
    commands = iter(['bb_config {"runner":"unittest","modules":["demo"],"targets":[]}',
                     'mkdir -p "$PYTHONPATH"', 'bb_verify'])

    def fake(*_):
        fence = chr(96)*3
        block = fence+"bash\n"+next(commands)+"\n"+fence
        return dict(usage=dict(prompt_tokens=70, completion_tokens=20, total_tokens=90),
                    choices=[dict(message=dict(content=block), finish_reason="stop")])

    run = production.Run(tmp_path, .15, fake)
    monkeypatch.setattr(run, "eligible", lambda: iter([(1, 1, "fake")]))
    def stop(*_):
        raise BugBotError("verified environment")
    monkeypatch.setattr(run, "reproduce", stop)
    try:
        with pytest.raises(BugBotError, match="verified environment"):
            run.repair(source, "example/demo", executables=["demo.py"])
        assert run.info["passed"] == 1 and run.calls == 3
        cfg = json.loads((tmp_path/"environment-recipe.json").read_text())["config"]
        assert cfg["runner"] == "unittest" and cfg["modules"] == ["demo"]
        assert cfg["executables"] == ["demo.py"]
        assert (tmp_path/"environment-gate-1/repeat.json").exists()
    finally:
        if run.image != production.UNPACKAGED_IMAGE:
            environment_agent.remove_prepared_image(run.image)


def test_corrected_targets_cannot_hide_recorded_failure(repo, monkeypatch):
    (repo/"baseline.json").write_text(json.dumps({"a": "PASSED", "b": "FAILED"}))
    builder = SimpleNamespace(cfg=python_env.default_config(), image="local", version="3.12", deadline=100)
    run = SimpleNamespace(folder=repo, money=SimpleNamespace(spent=0))
    tools = environment_agent.Recovery(builder, run, repo)
    monkeypatch.setattr(python_env, "verify", lambda *_: (0, {"a": "PASSED"}, ""))
    fence = chr(96)*3
    tools.dispatch(fence+'bash\nbb_config {"targets":["tests"]}\n'+fence)
    stop, error = tools.dispatch(fence+"bash\nbb_verify\n"+fence)
    assert stop is None and "omitted prior tests" in error
    assert tools.result is None
