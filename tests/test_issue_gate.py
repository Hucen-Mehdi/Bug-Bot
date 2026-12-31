import json
import subprocess

import pytest

from bugbot import issue_gate as gate, production as p


@pytest.fixture
def response(monkeypatch):
    page = dict(hasNextPage=False)
    issue = dict(number=42, title="Parser drops empty strings", state="OPEN",
                 assignees=dict(totalCount=0), closedByPullRequestsReferences=dict(totalCount=0),
                 timelineItems=dict(pageInfo=page, nodes=[]))
    data = dict(issue=issue, pullRequests=dict(pageInfo=page, nodes=[]))
    monkeypatch.setattr(gate, "_query", lambda *_: data)
    return data


@pytest.mark.parametrize("why", ["assignees", "closedByPullRequestsReferences", "reference",
                                 "unlinked", "body", "missing", "closed", "incomplete"])
def test_unavailable(response, why):
    issue = response["issue"]
    if why in ("assignees", "closedByPullRequestsReferences"):
        issue[why]["totalCount"] = 1
    elif why == "reference":
        issue["timelineItems"]["nodes"].append(
            {"__typename": "CrossReferencedEvent", "source": {"__typename": "PullRequest", "state": "OPEN"}})
    elif why == "unlinked":
        issue["title"] = "Parser.read loses a line"
        response["pullRequests"]["nodes"].append(dict(title="Preserve lines in Parser.read", body=""))
    elif why == "body":
        response["pullRequests"]["nodes"].append(dict(title="Fix", body="See #42"))
    elif why == "missing":
        del issue["assignees"]
    elif why == "closed":
        issue["state"] = "CLOSED"
    else:
        issue["timelineItems"]["pageInfo"]["hasNextPage"] = True
    assert gate.blocked("org/repo", 42)


def test_paged_pr(response, monkeypatch):
    assert not gate.blocked("org/repo", 42)
    def query(slug, number, cursor):
        if cursor is None:
            return dict(response, pullRequests=dict(pageInfo=dict(hasNextPage=True, endCursor="next"), nodes=[]))
        assert cursor == "next"
        response["pullRequests"]["nodes"].append(dict(title="Work", body="Fixes #42"))
        return response
    monkeypatch.setattr(gate, "_query", query)
    assert gate.blocked("org/repo", 42) == "open PR match"


def test_unconfirmed_cannot_reach_provider(tmp_path, monkeypatch):
    def offline(*_):
        raise subprocess.TimeoutExpired("curl", 1)
    monkeypatch.setattr(gate, "_query", offline)
    monkeypatch.setattr(p, "issues", lambda _: [(1, 42, "report")])
    run = p.Run(tmp_path, .10, lambda *_: pytest.fail())
    with pytest.raises(p.BugBotError, match="No confirmed"):
        run.repair(tmp_path, "org/repo")
    assert run.calls == 0
    assert "timeout after 1s" in (tmp_path/"events.jsonl").read_text()


def test_recheck_only_before_draft(tmp_path, response, monkeypatch):
    monkeypatch.setattr(p, "issues", lambda _: [(5, 40, ""), (4, 41, ""), (3, 43, ""), (1, 42, "ok")])
    calls = []
    def fake(*_):
        calls.append(1)
        return dict(usage=dict(prompt_tokens=8, completion_tokens=2, total_tokens=10),
                    choices=[dict(message=dict(content="ok"), finish_reason="stop")])
    run = p.Run(tmp_path, .10, fake)
    run.slug = "org/repo"
    assert list(run.eligible()) == [(1, 42, "ok")]
    run.info["issue"] = 42
    response["issue"]["assignees"]["totalCount"] = 1
    run.money.request([], 30)
    run.money.request([], 30)
    with pytest.raises(p.BugBotError, match="assigned"):
        run.confirm_draft()
    assert len(calls) == run.calls == 2
    assert not (tmp_path/"draft.md").exists()


def test_batch_stops_for_reviewed_fix(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(p.loop, "must", lambda *_: "offline")
    monkeypatch.setattr(p, "usage", lambda: (1.0, 0))
    def clone(_, path, **kw):
        path.mkdir()
        return path
    monkeypatch.setattr(p, "clone_repository", clone)
    monkeypatch.setattr(p.python_env, "metadata", lambda _: dict(commit="abc", description="", executables=[]))
    def repair(self, *args, **kw):
        assert self.deterministic_only
        self.info.update(solved=True, stage="verified")
    monkeypatch.setattr(p.Run, "repair", repair)
    p.batch(["https://github.com/org/demo"]*10, total_cap=.50, per_repo=.10,
            stop_on_first=True, deterministic_only=True)
    results = list(tmp_path.glob("logs/*/*/result.json"))
    assert len(results) == 1 and json.loads(results[0].read_bytes())["cap"] == .10


def test_read_only_priority_and_errors(monkeypatch):
    monkeypatch.setenv("GITHUB_READ_ONLY_TOKEN", "readonly-example")
    monkeypatch.setenv("GH_TOKEN", "different")
    assert gate._token() == "readonly-example"
    err = subprocess.CalledProcessError(22, "curl", stderr=b"HTTP 403 readonly-example")
    reason = gate.error_reason(err)
    assert "403" in reason and "readonly-example" not in reason


def test_recent_example_first(monkeypatch):
    now = p.datetime.now(p.timezone.utc).isoformat()
    code = "~~~python\nimport demo\nassert demo.f() == 4\n~~~"
    rows = [dict(number=i, title="Bug: wrong result", body=body, labels=[], created_at=when)
            for i, body, when in [(1, code, now), (2, code, "2020-01-01T00:00:00Z"),
                                  (3, "~~~python\nimport demo\nassert broken(\n~~~", now)]]
    monkeypatch.setattr(p, "fetch", lambda *_: rows)
    assert p.issues("org/lib")[0][1] == 1
    assert p.runnable(">>> import demo\n>>> demo.f()")
    assert not p.runnable("import demo")
    assert not p.runnable(rows[2]["body"])


def test_per_reply_settlement_and_no_future_hold(tmp_path, monkeypatch):
    amounts = iter([(1, 110, .00005), (2, 220, .00010), (2, 220, .00010)])
    def read():
        requests, tokens, cost = next(amounts)
        return {"usage": {"total": dict(requests=requests, total_tokens=tokens, actual_cost=cost)}}
    monkeypatch.setattr(p, "account", read)
    def fake(payload, timeout):
        assert 0 < b.inflight <= b.cap - b.spent
        assert payload["max_tokens"] > 6000
        return dict(usage=dict(prompt_tokens=100, completion_tokens=10, total_tokens=110,
                               prompt_tokens_details=dict(cached_tokens=90)),
                    choices=[dict(message=dict(content="ok"), finish_reason="stop")])
    run = p.Run(tmp_path, .2, fake)
    run.meter = dict(requests=0, total_tokens=0, actual_cost=0)
    b = run.money
    b.rates = lambda _: (660, 22, 1980)
    b.settle = run.settle
    for expected in (50000, 100000, 100000 + 10*660 + 90*22 + 10*1980):
        b.request([], 30)
        assert b.spent == expected
        assert b.inflight == b.held == 0
    assert run.tokens == 330
    b.spent = b.cap - 1
    assert b.request([], 30) is None
    assert run.calls == 3
