"""Read current GitHub assignments and PR relationships before paid work."""
import json
import os
import re
import subprocess

_QUERY = """
query($owner:String!, $name:String!, $number:Int!, $cursor:String) {
  repository(owner:$owner, name:$name) {
    issue(number:$number) {
      number title state assignees(first:1) { totalCount }
      closedByPullRequestsReferences(first:1, includeClosedPrs:true) { totalCount }
      timelineItems(first:100, itemTypes:[CROSS_REFERENCED_EVENT,CONNECTED_EVENT]) {
        pageInfo { hasNextPage }
        nodes { __typename ... on CrossReferencedEvent {
          source { __typename ... on PullRequest { state } }
        } }
      }
    }
    pullRequests(first:100, states:[OPEN], after:$cursor) {
      pageInfo { hasNextPage endCursor }
      nodes { title body }
    }
  }
}
"""


def _token():
    token = os.getenv("GITHUB_READ_ONLY_TOKEN") or os.getenv("GH_TOKEN") or os.getenv("GITHUB_TOKEN")
    if not token and os.getenv("BUGBOT_USE_GIT_LOGIN") == "1":
        result = subprocess.run(
            ["git", "-c", "credential.interactive=false", "credential", "fill"],
            input=b"protocol=https\nhost=github.com\n\n", capture_output=True, check=True,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"}, timeout=10)
        token = next((x[9:].decode() for x in result.stdout.splitlines() if x.startswith(b"password=")), "")
    if not token or not re.fullmatch(r"[\w.-]+", token):
        raise ValueError("GitHub login unavailable")
    return token


def _query(slug, number, cursor):
    owner, name = slug.split("/")
    return graphql(_QUERY, dict(owner=owner, name=name, number=number, cursor=cursor))["repository"]


def graphql(query, variables):
    payload = json.dumps(dict(query=query, variables=variables))
    key = _token()
    config = 'header = "Authorization: Bearer ' + key + '"\n'
    result = subprocess.run(
        ["curl", "-q", "-fsS", "--compressed", "--max-time", "20", "--config", "-", "-H", "Content-Type: application/json",
         "--data", payload, "https://api.github.com/graphql"],
        input=config.encode(), capture_output=True, timeout=23, check=True)
    data = json.loads(result.stdout)
    if data.get("errors"):
        error = data["errors"][0]
        raise ValueError(("GraphQL " + str(error.get("type", "")) + " " +
                          str(error.get("message", "unknown error"))).replace(key, "[redacted]"))
    return data["data"]


def _possible_duplicate(title, pr):
    """Also screen unlinked PRs. Prefer skipping ambiguous overlaps to duplicate work."""
    def terms(text):
        return set(re.findall(r"\b[a-z][a-z0-9_]{3,}\b", text.casefold())) - {
            "with", "when", "from", "should", "does", "this", "that", "into", "after",
            "before", "using", "fails", "error", "wrong", "return", "returns", "instead",
        }
    titles = terms(title) & terms(pr["title"])
    text = (pr["title"]+"\n"+pr["body"]).casefold()
    symbols = re.findall(r"\b\w+(?:\.\w+)+\b|\b\w*_\w+\b|\b\w+(?=\()", title.casefold())
    return (title.strip().casefold() == pr["title"].strip().casefold()
            or any(len(symbol) >= 4 and symbol in text for symbol in symbols)
            or len(titles) >= 2
            or bool(titles and len(terms(title) & terms(text)) >= 3))


def blocked(slug, number):
    """Return a skip reason, or an empty string only after a complete check."""
    cursor = None
    try:
        for _ in range(10):
            repo = _query(slug, number, cursor)
            issue = repo["issue"]
            if issue["number"] != number or issue["state"] != "OPEN":
                return "not open"
            if issue["assignees"]["totalCount"] != 0:
                return "assigned"
            if issue["closedByPullRequestsReferences"]["totalCount"] != 0:
                return "closing PR"
            timeline = issue["timelineItems"]
            if timeline["pageInfo"]["hasNextPage"] is not False:
                return "incomplete issue timeline"
            for event in timeline["nodes"]:
                if event["__typename"] != "CrossReferencedEvent":
                    return "linked item"
                source = event["source"]
                if source["__typename"] == "PullRequest":
                    if source["state"] not in ("CLOSED", "MERGED"):
                        return "open PR reference"
                elif source["__typename"] != "Issue":
                    return "unknown reference"
            pulls = repo["pullRequests"]
            for pr in pulls["nodes"]:
                if (_possible_duplicate(issue["title"], pr) or
                        re.search(rf"(?:#|/issues/){number}\b", pr["title"]+"\n"+pr["body"])):
                    return "open PR match"
            page = pulls["pageInfo"]
            if page["hasNextPage"] is False:
                return ""
            cursor = page["endCursor"]
            if not cursor:
                break
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, AttributeError) as exc:
        return error_reason(exc)
    return "GitHub could not confirm: missing cursor or page limit"


def error_reason(exc):
    if isinstance(exc, subprocess.CalledProcessError):
        detail = f"exit {exc.returncode} " + (exc.stderr or b"").decode(errors="replace")
    elif isinstance(exc, subprocess.TimeoutExpired):
        detail = f"timeout after {exc.timeout}s"
    else:
        detail = str(exc)
    for name in ("GITHUB_READ_ONLY_TOKEN", "GH_TOKEN", "GITHUB_TOKEN"):
        if os.getenv(name):
            detail = detail.replace(os.getenv(name), "[redacted]")
    return f"GitHub could not confirm: {type(exc).__name__} {detail.strip()[:300]}"
