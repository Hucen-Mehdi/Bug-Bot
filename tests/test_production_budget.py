"""Offline production budget tests. No real model transport."""
import json
from types import SimpleNamespace

import pytest

from bugbot import production as prod
from bugbot.loop import production_budget as policy


def reply(command):
    block = chr(96)*3
    return dict(usage=dict(prompt_tokens=80, completion_tokens=20, total_tokens=100),
                choices=[dict(message=dict(content=block+"bash\n"+command+"\n"+block), finish_reason="stop")])


def test_progress_beyond_eight_then_six_stale(tmp_path, monkeypatch):
    run = prod.Run(tmp_path, .2, lambda *_: reply("cat something"))
    tools = prod.Tools(run, "reproducer", tmp_path, {}, lambda _: pytest.fail())
    def shell(*args, **kwargs):
        step = run.calls
        name = "first" if step < 9 else "second"
        output = str(min(step, 8))+" elapsed "+str(step)+"s"
        return SimpleNamespace(return_code=0, stdout=json.dumps([0, output, {}, "", [name]]))
    monkeypatch.setattr("bugbot.loop.tools.run_in_sandbox", shell)
    with pytest.raises(prod.BugBotError, match="no_progress"):
        run.session(tools, "report", prod.loop.MAX_STEPS)
    assert run.calls == run.turns == 15
    rows = [json.loads(line) for line in (tmp_path/"events.jsonl").read_text().splitlines()]
    events = [row for row in rows if row["event"] == "evidence"]
    assert events[8]["new"] == ["file"]
    assert [row["stale"] for row in events[-6:]] == list(range(1, 7))


def test_repeated_malformed_output_cannot_buy_turns(tmp_path):
    def fake(*_):
        data = reply("echo ignored")
        data["choices"][0]["message"]["content"] = "invalid"
        return data
    run = prod.Run(tmp_path, .2, fake)
    tools = prod.Tools(run, "reproducer", tmp_path, {}, lambda _: pytest.fail())
    with pytest.raises(prod.BugBotError, match="no_progress"):
        run.session(tools, "report", 40)
    assert run.calls == 6


def test_probe_change_resets_streak_once():
    meter = policy.Evidence()
    for _ in range(5):
        assert not meter.finish()[1]
    meter.observe("test", "assert value == 1")
    assert meter.finish() == (["test"], False)
    meter.observe("test", "assert value == 1")
    assert meter.finish() == ([], False)
    assert meter.stale == 1


def test_shared_limits_and_unused_surplus(tmp_path, monkeypatch):
    run = prod.Run(tmp_path, .20, lambda *_: pytest.fail())
    seen = []
    def fake(messages, log, paid, cost_cap, start, seconds, *, tools, limit):
        seen.append((tools.phase, paid.cap, paid.spent, limit))
        assert paid.cap == round(cost_cap*1e9)
        paid.spent += 10_000_000
        return "done", 2, 100
    monkeypatch.setattr(prod.loop, "run_turns", fake)
    for phase in ("reproducer", "fixer", "reviewer"):
        run.session(prod.Tools(run, phase, tmp_path, {}, None), "data", 40)
    assert seen == [("reproducer", 90_000_000, 0, 24), ("fixer", 170_000_000, 10_000_000, 34),
                    ("reviewer", 200_000_000, 20_000_000, 36)]
    assert run.money.cap == 200_000_000 and run.money.spent == 30_000_000


def test_holds_protect_downstream_money(tmp_path):
    run = prod.Run(tmp_path, .10, lambda *_: pytest.fail("No transport allowed"))
    run.money.held = run.money.spent = 45_000_000
    tools = prod.Tools(run, "reproducer", tmp_path, {}, None)
    with pytest.raises(prod.BugBotError, match="budget"):
        run.session(tools, "", 40)
    assert run.money.cap == 100_000_000 and run.money.spent == 45_000_000


def test_time_reserves_and_hard_turn_ceiling(tmp_path, monkeypatch):
    run = prod.Run(tmp_path, .2, lambda *_: pytest.fail())
    run.turns = 24
    with pytest.raises(prod.BugBotError, match="Run limit"):
        run.session(prod.Tools(run, "reproducer", tmp_path, {}, None), "", 40)
    b = run.budget
    assert b.turns("fixer", 24) == 12 and b.turns("reviewer", 36) == 4
    monkeypatch.setattr(policy.time, "monotonic", lambda: b.deadline("reproducer")+1)
    with pytest.raises(prod.BugBotError, match="time limit"):
        b.seconds("reproducer", 90)
    assert b.seconds("fixer", 90) == 90
    assert b.deadline("reviewer") == run.start+policy.REPO_SECONDS
