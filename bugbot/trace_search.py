"""One bounded production run for issues reporting Python tracebacks."""
import ast
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

from bugbot import issue_gate, production as p
from bugbot.core.errors import BugBotError
from bugbot.loop.production_budget import RepoBudget

QUERY = ('is:issue is:open label:bug no:assignee -linked:pr language:Python '
         'created:>=2026-10-01 "Traceback (most recent call last)" in:body archived:false')
SEARCH = """
query($q:String!, $after:String) {
  search(type:ISSUE, query:$q, first:30, after:$after) {
    pageInfo { hasNextPage endCursor }
    nodes { ... on Issue {
      title body number createdAt state assignees(first:1){totalCount}
      closedByPullRequestsReferences(first:1,includeClosedPrs:true){totalCount}
      repository { id nameWithOwner description isArchived isPrivate isFork isDisabled diskUsage
                   pushedAt primaryLanguage {name} stargazerCount }
    }}
  }
}
"""
FRAME = re.compile(r'^\s*File "([^"]+\.py)", line \d+, in ([A-Za-z_]\w*|<[^>]+>)\s*$')
EXCEPTION = re.compile(r'^(?:[\w.]+\.)?([A-Z]\w*)(?::|$)')


def traceback_key(body):
    """Select the final exception's deepest Python frame, never a caller."""
    parts = re.split(r'Traceback \(most recent call last\):', body)
    if len(parts) == 1:
        return
    frame = None
    for line in parts[-1].splitlines():
        line = line.strip()
        if line.startswith('File "'):
            frame = FRAME.match(line)
        elif frame and (exc := EXCEPTION.match(line)):
            if frame[2].startswith("<"):
                return
            return exc[1], frame[2], frame[1].replace("\\", "/")


MERGES = """
query($ids:[ID!]!) {
  nodes(ids:$ids) { ... on Repository {
    id repositoryTopics(first:30) { nodes { topic { name } } }
    pullRequests(first:40, states:[MERGED], orderBy:{field:UPDATED_AT,direction:DESC}) {
      nodes { number mergedAt authorAssociation author { __typename login } }
    }
  }}
}
"""
EXERCISE = re.compile(
    r"(?i)\b(?:demos?|tutorials?|practi[cs]e|katas?|exercises?|toy project|example repo(?:sitory)?|"
    r"sample (?:app|project|repo)|deliberately (?:broken|buggy)|intentionally (?:broken|buggy)|"
    r"(?:buggy|bug fixing) (?:app|repo|project|benchmark)|planted bugs|seeded bugs)\b"
)


def exercise(text):
    return bool(EXERCISE.search(re.sub(r"[-_]+", " ", text)))


def external_merges(repo, details, now):
    if any(exercise(node["topic"]["name"]) for node in details["repositoryTopics"]["nodes"]):
        return []
    owner = repo["nameWithOwner"].split("/")[0].casefold()
    matches = {}
    for pr in details["pullRequests"]["nodes"]:
        author = pr.get("author") or {}
        if (author.get("__typename") != "User" or not pr.get("mergedAt")
                or pr["authorAssociation"] not in {"CONTRIBUTOR", "FIRST_TIMER", "FIRST_TIME_CONTRIBUTOR", "NONE"}
                or author["login"].casefold() == owner or re.search(r"(?i)(?:^|[-_])bot$|\[bot\]$", author["login"])):
            continue
        age = (now - datetime.fromisoformat(pr["mergedAt"].replace("Z", "+00:00"))).total_seconds()
        if 0 <= age <= 90 * 86400:
            matches[pr["number"]] = pr
    return list(matches.values())


def rank(row, now):
    if not row or row["state"] != "OPEN" or row["assignees"]["totalCount"] or row["closedByPullRequestsReferences"]["totalCount"]:
        return
    repo = row["repository"]
    if (repo["stargazerCount"] < 100 or exercise(repo["nameWithOwner"].split("/")[-1])
            or exercise(repo.get("description") or "")
            or repo["isPrivate"] or repo["isFork"] or repo["isArchived"] or repo["isDisabled"]
            or (repo["primaryLanguage"] or {}).get("name") != "Python"
            or not 0 < (repo["diskUsage"] or 0) <= 25000 or not repo["pushedAt"]
            or (now - datetime.fromisoformat(repo["pushedAt"].replace("Z", "+00:00"))).days > 90):
        return
    body = row["body"]
    if re.search(r"security|vulnerab|exploit|CVE-|injection|denial of service|malware|credential|(?:api[_ -]?key|token)\s*[:=]",
                 row["title"]+"\n"+body, re.I):
        return
    key = traceback_key(body)
    if not key or key[0] in {"ImportError", "ModuleNotFoundError", "PermissionError", "ConnectionError",
                             "TimeoutError", "FileNotFoundError", "HTTPError", "OSError"}:
        return
    # Favor self-contained examples and frames in the reporting project.
    project = re.sub(r"[-_.]", "", repo["nameWithOwner"].split("/")[1].lower())
    own = project in re.sub(r"[-_.]", "", key[2].lower())
    score = (int(p.runnable(body[:4000])), int(own), int(repo["diskUsage"] <= 5000),
             int(repo["stargazerCount"] >= 20), row["createdAt"])
    return score, key


def discover(deadline, *, exclude=(), limit=25):
    excluded = {url.casefold() for url in exclude}
    best = {}
    cursor = None
    now = datetime.now(timezone.utc)
    for _ in range(34):
        if time.monotonic() >= deadline:
            break
        try:
            page = issue_gate.graphql(SEARCH, {"q": QUERY, "after": cursor})["search"]
        except Exception as exc:
            print(issue_gate.error_reason(exc), flush=True)
            if len(best) >= 75:
                break
            if time.monotonic() < deadline:
                time.sleep(2)
            continue
        for row in page["nodes"]:
            ranked = rank(row, now)
            if ranked:
                url = "https://github.com/"+row["repository"]["nameWithOwner"]
                if url.casefold() in excluded:
                    continue
                if url not in best or best[url][0] < ranked[0]:
                    best[url] = (*ranked, row)
        cursor = page["pageInfo"]["endCursor"]
        if not page["pageInfo"]["hasNextPage"] or len(best) >= 75:
            break
    selected = {}
    ordered = sorted(best.items(), key=lambda item: item[1][0], reverse=True)
    for i in range(0, len(ordered), 8):
        if time.monotonic() >= deadline:
            break
        chunk = ordered[i:i+8]
        ids = [item[2]["repository"]["id"] for _, item in chunk]
        try:
            nodes = issue_gate.graphql(MERGES, {"ids": ids})["nodes"]
        except Exception as exc:
            print(issue_gate.error_reason(exc), flush=True)
            continue
        for (url, item), details in zip(chunk, nodes):
            repo = item[2]["repository"]
            if not details or details["id"] != repo["id"]:
                continue
            proof = external_merges(repo, details, now)
            if len(proof) >= 2:
                repo["externalMerges"] = proof[:2]
                selected[url] = item
                if len(selected) >= limit:
                    return selected
    return selected


def policy_doc(rel):
    path = Path(rel.lower())
    if path.suffix not in {"", ".md", ".mdx", ".rst", ".txt", ".adoc", ".markdown"}:
        return False
    if path.parent.as_posix() == ".github/pull_request_template":
        return True
    if len(path.parts) > 1 and path.parts[0] not in {".github", "docs", "doc", "documentation"}:
        return False
    if path.stem == "readme":
        return len(path.parts) == 1 or path.parent.as_posix() == ".github"
    return bool(re.fullmatch(
        r"contribut(?:e|ing|ions?|ors?)|developers?|governance|pull.request.template|code.of.conduct|"
        r"agents|claude|development|(?:generative.)?ai|llm|polic(?:y|ies)|"
        r".*(?:polic(?:y|ies)|guidelines|contribut(?:ing|ions?))|(?:ai|llm)[._-].*", path.stem))


def policy(repo):
    """Skip restrictive or ambiguous AI policies in the checked-out contribution files."""
    checked = []
    for path in repo.rglob("*"):
        rel = path.relative_to(repo).as_posix()
        if not path.is_file() or path.is_symlink():
            continue
        if not policy_doc(rel):
            continue
        if path.stat().st_size > 1_000_000:
            raise BugBotError("Policy file too large: "+rel)
        checked.append(rel)
        text = " ".join(path.read_text(encoding="utf-8", errors="replace").split())
        if rel.lower().startswith("readme") and re.search(
                r"(?i)\b(?:intentionally buggy|deliberately broken|practice repository|"
                r"used to demonstrate|(?:this|a) (?:tiny )?(?:demo|tutorial|practice) (?:project|repository|app))\b",
                text[:1500]):
            raise BugBotError("Demonstration or practice repository")
        for hit in re.finditer(r"(?i)\b(?:ai|llms?|chatgpt|copilot|generative artificial intelligence|large language models?)\b", text):
            context = text[max(0,hit.start()-170):hit.end()+170]
            if re.search(r"(?i)\b(?:not|no|never|prohibit\w*|ban(?:ned)?|forbid\w*|disallow\w*|reject\w*|avoid|decline\w*|closed?|only|unacceptable|human.written|don.t|won.t|isn.t|aren.t|against)\b", context):
                raise BugBotError("Restrictive or ambiguous AI guidance in "+rel)
    if not checked:
        raise BugBotError("No readable contribution guidance")
    return checked


def suppression(old, new):
    """Conservatively decline new silent handlers or suppression-only changes."""
    def handlers(src):
        result = []
        for node in ast.walk(ast.parse(src)):
            if isinstance(node, ast.ExceptHandler):
                if not any(isinstance(x, ast.Raise) for x in node.body):
                    result.append(ast.dump(node))
            if isinstance(node, ast.Call) and ast.unparse(node.func).split(".")[-1] == "suppress":
                result.append(ast.dump(node))
            if isinstance(node, ast.Try) and any(isinstance(x, ast.Return) for x in node.finalbody):
                result.append(ast.dump(node))
        return result
    previous = handlers(old)
    for item in handlers(new):
        if item not in previous:
            return True
        previous.remove(item)
    return False


def matches(key, out):
    records = re.findall(r"^BB_EXCEPTION (.+)$", out, re.M)
    if len(records) != 1:
        return False
    actual = json.loads(records[0])
    return (len(actual) == 3 and tuple(actual[:2]) == key[:2]
            and Path(actual[2]).name == key[2].split("/")[-1]
            and Path(actual[2]).name != p.TEST)


class TimedBudget(RepoBudget):
    def deadline(self, phase):
        return min(self.end, super().deadline(phase))


class TraceRun(p.Run):
    full_discovery = True

    def __init__(self, folder, cap, selected, end):
        super().__init__(folder, cap)
        _, self.key, self.row = selected
        self.budget = TimedBudget(self.start, self.money.cap, p.loop.MAX_STEPS)
        self.budget.end = end
        self.deterministic_only = True
        self.info["issue"] = self.row["number"]

    def eligible(self):
        n = self.row["number"]
        self.info["issue"] = n
        reason = issue_gate.blocked(self.slug, n)
        if reason:
            raise BugBotError(reason)
        body = self.row["body"]
        # Keep the reported example and the actual failing end of the trace.
        if len(body) > 6500:
            pos = body.rfind("Traceback (most recent call last)")
            body = body[:2700]+"\n...\n"+body[pos:][-3700:]
        yield 1, n, self.row["title"]+"\n"+body

    def repair(self, repo, slug, *args, **kwargs):
        self.info["stage"] = "policy"
        self.save("screen.json", json.dumps(dict(query=QUERY, issue=self.row["number"],
                  repository=self.row["repository"], expected=self.key, policies=policy(repo))))
        return super().repair(repo, slug, *args, **kwargs)

    def reproduce(self, repo, slug, tree):
        if self.pre_existing:
            raise BugBotError("Pre-existing suite failures")
        self.original = tree
        return super().reproduce(repo, slug, tree)

    def session(self, tools, evidence, limit):
        if tools.phase == "environment":
            return super().session(tools, evidence, limit)
        requirements = {
            "reproducer": "Use a meaningful assertion on the expected result. Leave the reported exception uncaught. "
                          f"The original must raise {self.key[0]} in {self.key[1]} in {self.key[2].split('/')[-1]}.",
            "fixer": "Fix the cause. Do not silence or catch the error to pass. Make a focused edit and verify.",
            "reviewer": "Check that the assertion verifies correct behavior and the fix preserves valid errors. "
                        "If the change merely hides the exception, do not accept it. Use bb_skip if unsure.",
        }
        result = super().session(tools, requirements[tools.phase]+"\n"+evidence, limit)
        self.log(dict(event="trace_stop", phase=tools.phase, reason=result))
        return result

    def test(self, repo, name, probe=False):
        rc, states, out = super().test(repo, name, probe)
        if name.startswith("red-"):
            code = ast.parse((repo/p.TEST).read_bytes())
            if (not any(isinstance(node, ast.Assert) for node in ast.walk(code))
                    or any(isinstance(node, (ast.Raise, ast.ExceptHandler)) for node in ast.walk(code))):
                return rc, {}, out+"\nDo not catch or raise. Assert the intended result."
        if name.startswith("red-") and not matches(self.key, out):
            self.log(dict(event="trace_mismatch", expected=self.key, label=name))
            return rc, {}, out+"\nException or innermost function did not match the reported traceback."
        return rc, states, out

    def verify_candidate(self, work, code, required, label):
        if not any(isinstance(node, ast.Assert) for node in ast.walk(ast.parse(code))):
            return 0, "A successful result assertion is required."
        for name, old in self.original.items():
            new = (work/name).read_bytes()
            if new != old and suppression(old, new):
                return 0, "New exception suppression detected. Address the underlying cause."
        return super().verify_candidate(work, code, required, label)

    def traced_request(self, body, timeout):
        return super().traced_request(body, self.budget.seconds(self.phase, timeout))


def main():
    load_dotenv(Path.cwd()/".env")
    end = time.monotonic() + 3*3600 - 150
    pool = discover(end)
    if not pool:
        raise BugBotError("No matching public issues")
    def factory(folder, cap, url):
        return TraceRun(folder, cap, pool[url], end)
    root = p.batch(list(pool), per_repo=.15, total_cap=min(1., .15*len(pool)), deterministic_only=True,
                   stop_on_first=True, factory=factory, deadline=end)
    (root/"selection.json").write_text(json.dumps({url: entry[2]["number"] for url,entry in pool.items()}))


if __name__ == "__main__":
    main()
