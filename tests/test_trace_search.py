from datetime import datetime, timezone
import json
import os

import pytest

from bugbot import trace_search as t
from bugbot.execution import python_env

BODY = """Example
Traceback (most recent call last):
  File "a.py", line 3, in caller
    return parse(s)
  File "/lib/foo/bar.py", line 22, in parse
    int(x)
ValueError: invalid
"""
KEY = ("ValueError", "parse", "/lib/foo/bar.py")


def test_final_frame_and_exception():
    assert t.traceback_key(BODY) == KEY
    assert not t.traceback_key("ValueError: invalid")
    assert not t.traceback_key(BODY.replace("parse\n", "<module>\n"))
    assert t.traceback_key(BODY+BODY.replace("ValueError", "demo.ParseError"))[0] == "ParseError"
    for kind, func, name, match in [
        ("ValueError", "parse", "bar.py", True),
        ("ValueError", "caller", "bar.py", False),
        ("TypeError", "parse", "bar.py", False),
        ("ValueError", "parse", "other.py", False),
    ]:
        line = "BB_EXCEPTION "+json.dumps([kind,func,"/tmp/"+name])
        assert t.matches(KEY, line) == match
        assert not t.matches(KEY, line+"\n"+line)
    assert not t.matches(KEY, BODY)


def test_selection():
    now = datetime.now(timezone.utc)
    repo = dict(nameWithOwner="org/foo", primaryLanguage=dict(name="Python"), isPrivate=False,
                isArchived=False, isFork=False, isDisabled=False, diskUsage=1500, pushedAt=now.isoformat(),
                stargazerCount=200)
    row = dict(body=BODY, title="bug", state="OPEN", createdAt=now.isoformat(),
               repository=repo, assignees=dict(totalCount=0), closedByPullRequestsReferences=dict(totalCount=0))
    assert t.rank(row, now)[1] == KEY
    for edit in [dict(isArchived=True),dict(diskUsage=50000),dict(pushedAt="2020-01-01T00:00:00Z")]:
        assert not t.rank(dict(row,repository=dict(repo,**edit)), now)
    assert not t.rank(dict(row,assignees=dict(totalCount=1)), now)


def test_contribution_screen(tmp_path):
    path = tmp_path/"CONTRIBUTING.md"
    path.write_text("Use pytest. Disclose AI assistance.")
    assert t.policy(tmp_path) == [path.name]
    path.write_text("We do not accept AI-generated PRs.")
    with pytest.raises(t.BugBotError):
        t.policy(tmp_path)


def test_suppression():
    original = "def parse(x): return int(x)"
    for action in ["pass", "return None", "print(x)"]:
        assert t.suppression(original, "def parse(x):\n try: return int(x)\n except ValueError: "+action)
    assert t.suppression(original, "with contextlib.suppress(ValueError):\n parse(x)")
    assert not t.suppression(original, "def parse(x): return int(x.strip())")


@pytest.mark.skipif(not os.environ.get("BB_DOCKER_TEST"), reason="offline container")
def test_failure_from_real_pytest(tmp_path):
    (tmp_path/"bar.py").write_text("def parse(x): return int(x)")
    (tmp_path/t.p.TEST).write_text("from bar import parse\ndef test_regression(): assert parse('bad') == 0")
    rc, states, out = python_env.execute(tmp_path, t.p.UNPACKAGED_IMAGE, python_env.plan(tmp_path), t.p.TEST)
    assert rc == 1 and states == {t.p.TEST+"::test_regression": "FAILED"}
    assert t.matches(KEY, out)
