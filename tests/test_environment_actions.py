import os
import subprocess
import time
from types import SimpleNamespace

import pytest

from bugbot import production
from bugbot.execution import environment_agent, python_env


class Recorder(environment_agent.Recovery):
    def __init__(self, fail=None):
        self.seen, self.fail = [], fail

    def run_action(self, action):
        self.seen.append(action)
        return (None, "Rolled back. boom") if action == self.fail else (None, "ok")


def test_combined_block_runs_in_order():
    tools = Recorder()
    tools.dispatch("```bash\nbb_python 3.14\npip install -e .\npip install pytest-mock\nbb_verify\n```")
    assert tools.seen == ["bb_python 3.14", "pip install -e .\npip install pytest-mock", "bb_verify"]


def test_failed_step_stops_before_verify():
    tools = Recorder(fail="pip install nope")
    tools.dispatch("```bash\npip install nope\nbb_verify\n```")
    assert tools.seen == ["pip install nope"]


def test_single_keyword_is_unchanged():
    tools = Recorder()
    tools.dispatch("```bash\nbb_verify\n```")
    assert tools.seen == ["bb_verify"]


def test_rejected_config_does_not_verify_old_snapshot(tmp_path):
    builder = SimpleNamespace(cfg=python_env.default_config(), image="old")
    run = SimpleNamespace(folder=tmp_path, money=SimpleNamespace(spent=0))
    tools = environment_agent.Recovery(builder, run, tmp_path)
    fence = chr(96)*3
    state, message = tools.dispatch(fence+'bash\nbb_config {"runner":"invalid"}\nbb_verify\n'+fence)
    assert state is None and "Config rejected" in message
    assert tools.count == 0


@pytest.mark.parametrize("missing", ["fixture 'mocker' not found", "ModuleNotFoundError: No module named 'example'"])
def test_missing_dependency_does_not_finish_setup(tmp_path, monkeypatch, missing):
    def verify(repo, image, cfg, folder):
        (folder/"baseline.log").write_text("E   "+missing+"\n")
        return 1, {"a": "PASSED", "b": "PASSED", "c": "ERROR"}, ""
    monkeypatch.setattr(python_env, "verify", verify)
    builder = SimpleNamespace(cfg=python_env.default_config(), image="local", version="3.12", deadline=100)
    run = SimpleNamespace(folder=tmp_path, money=SimpleNamespace(spent=0))
    tools = environment_agent.Recovery(builder, run, tmp_path)
    state, msg = tools.run_action("bb_verify")
    assert state is None and "Missing test dependency: "+missing in msg
    assert tools.result is None


def test_setup_keeps_reproduction_turns_and_charges_money(tmp_path, monkeypatch):
    run = production.Run(tmp_path, .15, lambda *_: pytest.fail("no model"))
    run.cfg = python_env.default_config()
    builder = SimpleNamespace(image="snapshot", deadline=time.monotonic()+900, discard=lambda: None)
    monkeypatch.setattr(environment_agent, "Builder", lambda *args: builder)
    def fake(messages, log, paid, cost_cap, start, seconds, *, tools, limit):
        assert limit == 24 and paid.cap == 50_000_000
        assert 890 < seconds <= 900
        tools.result = (0, {"a": "PASSED"}, "")
        paid.spent += 1_000_000
        return "ready", 24, 100
    monkeypatch.setattr(production.loop, "run_turns", fake)
    environment_agent.recover(run, tmp_path, None, "initial failure")
    assert run.turns == 0 and run.budget.turns("reproducer", run.turns) == 24
    assert run.money.spent == 1_000_000 and run.money.cap == 150_000_000


@pytest.mark.skipif(not os.getenv("BB_DOCKER_TEST"), reason="requires local Docker")
def test_combined_setup_in_python314(tmp_path, monkeypatch):
    if subprocess.run(["docker", "image", "inspect", "python:3.14-slim"], capture_output=True).returncode:
        pytest.skip("requires cached Python 3.14")
    monkeypatch.setenv("BUGBOT_OFFLINE_SETUP", "1")
    source = tmp_path/"project"
    source.mkdir()
    (source/"demo.py").write_text("value = 7\n")
    (source/"test_demo.py").write_text("import unittest, sys, demo\nclass T(unittest.TestCase):\n"
        "    def test_version(self): self.assertEqual(sys.version_info[:2], (3, 14))\n"
        "    def test_value(self): self.assertEqual(demo.value, 7)\n")
    def fake(payload, timeout):
        fence = chr(96)*3
        block = fence+'bash\nbb_python 3.14\nmkdir -p "$PYTHONPATH"\npython -V\nbb_verify\n'+fence
        return dict(usage=dict(prompt_tokens=90, completion_tokens=40, total_tokens=130),
                    choices=[dict(message=dict(content=block), finish_reason="stop")])
    run = production.Run(tmp_path, .15, fake)
    run.cfg = dict(python_env.default_config(), modules=["demo"], runner="unittest", targets=["discover"])
    try:
        rc, cases, _ = environment_agent.recover(run, source, None, "setup")
        assert rc == 0 and list(cases.values()) == ["PASSED", "PASSED"]
        assert run.calls == 1 and run.turns == 0
    finally:
        if run.image != production.UNPACKAGED_IMAGE:
            environment_agent.remove_prepared_image(run.image)
