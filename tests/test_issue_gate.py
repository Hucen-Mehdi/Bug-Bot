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


def test_recheck_before_every_request(tmp_path, response, monkeypatch):
    monkeypatch.setattr(p, "issues", lambda _: [(5, 40, ""), (4, 41, ""), (3, 43, ""), (1, 42, "ok")])
    calls = []
    run = p.Run(tmp_path, .10, lambda *_: calls.append(1))
    run.slug = "org/repo"
    assert list(run.eligible()) == [(1, 42, "ok")]
    run.info["issue"] = 42
    run.checked_request({}, 30)
    response["issue"]["assignees"]["totalCount"] = 1
    with pytest.raises(p.BugBotError, match="assigned"):
        run.checked_request({}, 30)
    assert len(calls) == run.calls == 1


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
