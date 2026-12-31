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


def test_filter_rejects_training_repos_and_low_stars():
    for name in ["shop-demo", "python_tutorial", "practice-repo", "intentionally-buggy", "deliberately broken"]:
        assert t.exercise(name)
    assert not t.exercise("demography")
    now = datetime.now(timezone.utc)
    row = dict(state="OPEN", assignees=dict(totalCount=0), closedByPullRequestsReferences=dict(totalCount=0),
               repository=dict(stargazerCount=99))
    assert t.rank(row, now) is None


def test_only_recent_external_human_merges():
    now = datetime.now(timezone.utc)
    repo = dict(nameWithOwner="owner/project")
    pr = dict(number=1, author=dict(login="outside", __typename="User"),
              authorAssociation="CONTRIBUTOR", mergedAt=now.isoformat())
    details = dict(repositoryTopics=dict(nodes=[]), pullRequests=dict(nodes=[
        pr, pr, dict(pr, number=2, authorAssociation="FIRST_TIME_CONTRIBUTOR"),
        dict(pr, number=3, authorAssociation="MEMBER"),
        dict(pr, number=4, authorAssociation="COLLABORATOR"),
        dict(pr, number=5, author=dict(login="owner", __typename="User")),
        dict(pr, number=6, author=dict(login="service", __typename="Bot")),
        dict(pr, number=7, mergedAt="2020-01-01T00:00:00Z")]))
    assert [x["number"] for x in t.external_merges(repo, details, now)] == [1, 2]
    details["repositoryTopics"]["nodes"].append({"topic":{"name":"tutorial"}})
    assert not t.external_merges(repo, details, now)


def test_policy_files_only(tmp_path):
    (tmp_path/"src").mkdir()
    (tmp_path/"src/agents.py").write_text("No AI-generated patches")
    (tmp_path/"CONTRIBUTING.rst").write_text("Run pytest.")
    assert t.policy(tmp_path) == ["CONTRIBUTING.rst"]
    assert t.policy_doc("docs/ai-policy.md")
    assert t.policy_doc(".github/PULL_REQUEST_TEMPLATE/bug.md")
    assert not t.policy_doc("docs/agents.py")
    assert not t.policy_doc("src/README.md")
    (tmp_path/"AI_POLICY.md").write_text("We do not accept AI-generated code.")
    with pytest.raises(t.BugBotError):
        t.policy(tmp_path)


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("baseline", ["planning", "failures"])
def test_trace_respects_setup_mode(tmp_path, monkeypatch, enabled, baseline):
    import time
    source = tmp_path/"src"
    source.mkdir()
    (source/"README.md").write_text("Local test library.")
    (source/"example.py").write_text("count = 2")
    if baseline == "planning":
        (source/"tox.ini").write_text("bad config")
    else:
        monkeypatch.setattr(python_env, "verify", lambda *_: (1, {"a":"PASSED","b":"FAILED"}, ""))
    run = t.TraceRun(tmp_path, .15, (0, KEY, {"number":1, "repository":{}, "body":BODY, "title":"example"}), time.monotonic()+300)
    run.deterministic_only = not enabled
    monkeypatch.setattr(t.issue_gate, "blocked", lambda *_: "")
    def recover(run, repo, history, exc):
        from types import SimpleNamespace
        tool = SimpleNamespace(phase="environment", prompt="prepare", deadline=time.monotonic()+120)
        return run.session(tool, str(exc), 10)
    def turns(messages, *args, **kwargs):
        assert messages[0]["content"] == "prepare"
        raise t.BugBotError("environment call reached")
    monkeypatch.setattr(t.p.environment_agent, "recover", recover)
    monkeypatch.setattr(t.p.loop, "run_turns", turns)
    with pytest.raises(t.BugBotError, match="environment call reached" if enabled else "Planning failed|Pre-existing suite failures"):
        run.repair(source, "org/repo")
