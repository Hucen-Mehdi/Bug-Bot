from types import SimpleNamespace

import pytest

from bugbot.repository.hypotheses import follow_up, investigate
from bugbot.repository.localize import seed

FILES = {
    "a.py": "def f(x):\n    if x:\n        return 1\n    return None",
    "b.py": "def g():\n    return f(0)",
    "test_a.py": "assert g()",
}
LINKS = [
    ["arc", "a.py", 2, "", 3, 2, 0],
    ["arc", "a.py", 2, "", 4, 0, 3],
    ["call", "b.py", 2, "a.py", 1, 1, 0],
    ["call", "b.py", 2, "b.py", 1, 0, 1],
]


def runtime(**updates):
    return {"status": "ok", "controls": 3, "failures": 2, "links": LINKS, "rows": [], **updates}


def test_control_at_same_site_required():
    leads = investigate(FILES, runtime())
    assert [h["kind"] for h in leads] == ["arc", "call"]
    assert leads[0]["alternatives"] == ["line 4"]
    assert not investigate(FILES, runtime(links=LINKS[:1]))
    assert not investigate(FILES, runtime(links=[*LINKS[:2], ["arc", "a.py", 2, "", 3, 0, 1]]))
    assert not investigate(FILES, runtime(links=[["call", "test_a.py", 1, "b.py", 1, 2, 0]]))


@pytest.mark.parametrize("updates", [{"capped": True}, {"controls": 0}, {"status": "timeout"}])
def test_inconclusive_trace(updates):
    assert not investigate(FILES, runtime(**updates))


def test_return_categories_compare_same_function_only():
    links = [["return", "a.py", 3, "number", 1, 2, 0], ["return", "a.py", 4, "none", 1, 0, 3]]
    assert investigate(FILES, runtime(links=links))[0]["prediction"] == "number"
    links[1][4] = 4
    assert not investigate(FILES, runtime(links=links))


def test_fresh_alternative_after_failed_patch():
    leads = investigate(FILES, runtime())
    tools = SimpleNamespace(history=[], seen=set(), read=lambda cmd: cmd["path"])
    assert follow_up(tools, leads, ["a.py"], "first idea") == leads[1]
    assert "first idea" in tools.history[-1]
    tools.seen.update({("a.py", 2), ("b.py", 2)})
    assert follow_up(tools, leads, ["a.py"], "second idea") is None


def test_preserves_two_initial_windows(monkeypatch):
    anchors = [(1, path, 1, "static") for path in ("c.py", "d.py", "e.py")]
    monkeypatch.setattr("bugbot.repository.localize.locate", lambda *a: anchors)
    files = {**FILES, **{a[1]: "pass" for a in anchors}}
    tools = SimpleNamespace(
        files=files, history=[], seen=set(), limit=24000, read=lambda cmd: "text"
    )
    chosen = seed(tools, "", [], leads=investigate(files, runtime()))
    assert [a["path"] for a in chosen] == ["c.py", "d.py", "a.py"]
    assert "Hypotheses" in tools.history[0]
