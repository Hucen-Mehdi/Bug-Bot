"""Autonomous Python issue repair. Run python -m bugbot.production URL [URL ...]."""
import ast
import configparser
import csv
import difflib
from datetime import datetime, timezone
import itertools
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from uuid import uuid4

from dotenv import load_dotenv
from bugbot.loop import agent as loop
from bugbot.loop.production_budget import RepoBudget
from bugbot.loop.tools import Tools, RULES, ROLES, workspace_facts
import openmo_stream
from bugbot import issue_gate
from bugbot.core.auto import candidate_diff
from bugbot.core.errors import BugBotError
from bugbot.core.patch_review import review_changes
from bugbot.execution import environment_agent, python_env
from bugbot.execution.sandbox import _ignored_entries, remove_prepared_image
from bugbot.patches.edit import _is_test_path
from bugbot.repository.manager import clone_repository

DISCLOSURE = ("This pull request was produced by an autonomous agent I built. "
              "Please tell me if you would rather not receive such contributions.")
TEST = "test_bugbot_issue.py"
UNPACKAGED_IMAGE = "bb-prod9:more"


def fetch(url, key=None):
    config = ""
    if key:
        if not re.fullmatch(r"[\w.-]+", key):
            raise ValueError("Invalid key format")
        config = 'header = "Authorization: Bearer ' + key + '"\n'
    p = subprocess.run(["curl", "-q", "-fsS", "--compressed", "--max-time", "20", "--config", "-", url],
                       input=config.encode(), capture_output=True, timeout=23, check=True)
    return json.loads(p.stdout)


def account():
    return fetch("https://openmo.dev/v1/usage", os.environ["OPENMO_API_KEY"].strip())


def usage():
    data = account()
    values = float(data["remaining"]), float(data["usage"]["total"]["actual_cost"])
    if not all(math.isfinite(v) and v >= 0 for v in values):
        raise ValueError("Invalid billing")
    return values


def runnable(text):
    # Parse only. Never execute a report while ranking it.
    blocks = re.findall(r"(?ms)^(?:\x60{3}|~~~)(?:python|python3|py|pycon)?[ \t]*\r?\n(.*?)^(?:\x60{3}|~~~)", text)
    lines = [line[4:] for line in text.splitlines() if line.startswith((">>> ", "... "))]
    if lines:
        blocks.append("\n".join(lines))
    for snippet in blocks + [text]:
        if len(snippet) > 4000:
            continue
        try:
            nodes = list(ast.walk(ast.parse(snippet.strip())))
        except (SyntaxError, ValueError, RecursionError):
            continue
        if (any(isinstance(n, (ast.Import, ast.ImportFrom)) for n in nodes)
                and any(isinstance(n, (ast.Call, ast.Assert)) for n in nodes)):
            return True
    return False


def issues(slug):
    url = f"https://api.github.com/repos/{slug}/issues?state=open&sort=created&direction=desc&per_page=100"
    try:
        key = issue_gate._token() if (os.getenv("GITHUB_READ_ONLY_TOKEN") or os.getenv("GH_TOKEN")
                                     or os.getenv("GITHUB_TOKEN")) else None
        rows = fetch(url, key) if key else fetch(url)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise BugBotError(issue_gate.error_reason(exc)) from None
    now = datetime.now(timezone.utc)
    ranked = []
    for row in rows:
        if "pull_request" in row:
            continue
        title, body = row["title"], row.get("body") or ""
        labels = " ".join(x["name"] for x in row["labels"])
        text = title + "\n" + body[:4000]
        if re.search(r"security|vulnerab|exploit|CVE-|injection|denial of service|malware", text, re.I):
            continue
        if re.search(r"feature request|enhancement|documentation|install error", title+" "+labels, re.I):
            continue
        # Prefer reports that can be checked with a standalone Python regression.
        example = bool(re.search(r"(?m)^\s*(?:>>> |assert |from [\w.]+ import |import [\w.]+)", text))
        intermittent = bool(re.search(r"intermittent|randomly|occasionally|flaky|sometimes|sporadic", text, re.I))
        score = sum(w for w, pattern in [
            (5, r"assert |>>>"), (4, r"expected|should return|instead of"), (3, "~~~|" + chr(96)*3),
            (2, r"traceback|error:|incorrect|wrong|fails|unexpected"), (2, r"\bbug\b")
        ] if re.search(pattern, text+" "+labels, re.I))
        runs = runnable(body[:4000])
        bug = bool(re.search(r"\b(bug|regression|incorrect|unexpected|crash|fails|wrong)\b", title+" "+labels, re.I))
        if score or (runs and bug):
            created = row.get("created_at")
            age = (now - datetime.fromisoformat(created.replace("Z", "+00:00"))).days if created else 10000
            recent = 12 if age <= 90 else 6 if age <= 365 else 0
            ranked.append((score + 8*example + 24*runs + 8*bug + recent - 5*intermittent, row["number"], text))
    return sorted(ranked, reverse=True)


def sources(repo):
    return {p.relative_to(repo).as_posix(): p.read_bytes() for p in repo.rglob("*.py")
            if p.stat().st_size < 800000 and not _is_test_path(p.relative_to(repo))
            and p.name not in {"test.py", "tests.py", "setup.py", "conftest.py"}
            and not set(p.relative_to(repo).parts) & {"docs", "examples", "benchmarks", "testing"}}


def regression(code):
    if not isinstance(code, str) or len(code) > 4000:
        raise ValueError("Invalid probe")
    tree = ast.parse(code)
    funcs = [n for n in tree.body if not isinstance(n, (ast.Import, ast.ImportFrom))]
    if len(funcs) != 1 or not isinstance(funcs[0], ast.FunctionDef) or funcs[0].name != "test_regression":
        raise ValueError("Expected one regression")
    if re.search(r"\b(os|sys|subprocess|socket|open|exec|eval|compile|skip|xfail|exit|setattr|__import__|inspect|pathlib|builtins|importlib|shutil)\b", code):
        raise ValueError("Unsafe probe")
    if not any(isinstance(n, ast.Assert) and not isinstance(n.test, ast.Constant)
               or isinstance(n, ast.Call) and ast.unparse(n.func) == "pytest.raises"
               for n in ast.walk(funcs[0])):
        raise ValueError("Missing assertion")
    return code


def checked_diff(tree, after, cases):
    paths, diff = candidate_diff(tree, after, "python")
    if not paths or review_changes(tree, after, paths, cases):
        raise ValueError("Empty or test-dependent patch")
    for name in paths:
        ast.parse(after[name])
    return diff



def failure(out):
    return out.split(" FAILURES ", 1)[-1][-2300:]


class Run:
    def __init__(self, folder, cap, transport=None):
        self.folder = folder
        self.start = time.monotonic()
        self.image = UNPACKAGED_IMAGE
        self.tokens = self.calls = self.turns = 0
        self.info = dict(environment="deterministic", solved=False, stage="checkout", issue="", passed=0)
        self.pre_existing = {}
        self.review_checks = []
        self.slug = None
        self.deterministic_only = False
        self.money = loop.DeepSeekBudget(cap, self.log, transport or self.traced_request, metered=True)
        self.meter = None
        self.budget = RepoBudget(self.start, self.money.cap, loop.MAX_STEPS)
        self.phase = "environment"

    def eligible(self):
        for item in issues(self.slug):
            reason = issue_gate.blocked(self.slug, item[1])
            if reason:
                self.log(dict(event="skip_issue", issue=item[1], reason=reason))
                continue
            yield item

    def confirm_draft(self):
        if not self.slug:
            return
        number = self.info["issue"]
        reason = issue_gate.blocked(self.slug, number)
        self.log(dict(event="draft_check", issue=number, reason=reason))
        if reason:
            self.info["stage"] = "issue eligibility"
            raise BugBotError(f"Skipped #{number}: {reason}")

    def traced_request(self, body, timeout):
        if self.money.settle and self.meter is None:
            self.meter = account()["usage"]["total"]

        def save_trace(name, raw):
            (self.folder/f"request-{self.calls}-{name}").write_bytes(raw)
        return openmo_stream.send(body, timeout, trace=save_trace)

    def settle(self, usage):
        """Use only a matching account delta. A stale counter cannot imply a free reply."""
        try:
            current = account()["usage"]["total"]
            previous, self.meter = self.meter, current
            if (previous and current["requests"] == previous["requests"] + 1
                    and current["total_tokens"] - previous["total_tokens"] == usage["total_tokens"]):
                cost = round((current["actual_cost"] - previous["actual_cost"]) * 1e9)
                if cost > 0:
                    return cost
            self.log(dict(event="meter_unmatched", reason="account counters do not match reply"))
        except (KeyError, ValueError, TypeError, OSError, subprocess.SubprocessError) as exc:
            self.log(dict(event="meter_unmatched", reason=type(exc).__name__))
        return None

    def log(self, event):
        if event.get("event") == "request":
            self.calls += 1
        if event.get("event") == "usage":
            self.tokens += event["usage"]["total_tokens"]
        with (self.folder/"events.jsonl").open("a", encoding="utf8") as f:
            print(json.dumps(event), file=f)

    def save(self, name, text):
        (self.folder/name).write_bytes(text.encode("utf8"))

    def session(self, tools, evidence, limit):
        # Only evidence is handed across roles. No previous chat or tool history.
        messages = [dict(role="system", content=tools.prompt if tools.phase == "environment" else RULES+ROLES[tools.phase]),
                    dict(role="user", content=evidence)]
        self.phase = phase = tools.phase
        deadline = self.budget.deadline(phase)
        if phase == "environment":
            deadline = min(deadline, tools.deadline)
        remaining = deadline - time.monotonic()
        limit = min(limit, self.budget.turns(phase, self.turns))
        if limit <= 0 or remaining <= 0:
            raise BugBotError("Run limit: "+phase)
        original = self.money.cap
        self.money.cap = min(original, self.budget.ceiling(phase))
        try:
            self.log(dict(event="phase_budget", phase=phase, cap_nano=self.money.cap,
                          spent_nano=self.money.spent, seconds_left=remaining, turns_left=limit))
            reason, steps, tokens = loop.run_turns(
                messages, self.log, self.money, self.money.cap/1e9, time.time(),
                remaining, tools=tools, limit=limit)
        finally:
            self.money.cap = original
        if phase != "environment":  # setup turns must not starve reproduction and repair
            self.turns += steps
        self.log(dict(event="handoff", phase=tools.phase, reason=reason, steps=steps))
        if reason in {"no_progress", "budget", "cost_guard", "api_error", "time", "incomplete"}:
            raise BugBotError(reason)
        return reason

    def test(self, repo, name, probe=False):
        rc, states, out = python_env.execute(repo, self.image, dict(self.cfg, gate_deadline=self.budget.deadline(self.phase)),
                                              TEST if probe else None)
        self.save(name+".log", out)
        return rc, states, out

    def reproduce(self, repo, slug, tree):
        self.info["stage"] = "issue discovery"
        target = repo/TEST
        if target.exists():
            raise BugBotError("Probe path collision")

        def check(tools):
            code = regression(tools.probe)
            if code in tools.seen:
                return None, "Already tried this probe. Change the hypothesis."
            tools.seen.add(code)
            self.save(f"probe-{number}-{self.calls}.py", code)
            target.write_bytes(code.encode())
            try:
                signature = None
                for n in range(2):
                    rc, states, out = self.test(repo, f"red-{number}-{self.calls}-{n}", True)
                    if (rc != 1 or states != {TEST+"::test_regression": "FAILED"}
                            or re.search(r"(ImportError|ModuleNotFoundError|PermissionError|ConnectionError):", out)):
                        return None, "No valid reproduction:\n"+failure(out)
                    sig = re.findall(r"^E +(.+)", out, re.M)
                    if not sig or (signature and signature != sig):
                        return None, "Unstable failure:\n"+failure(out)
                    signature = sig
                tools.decision = failure(out)
                return "red", tools.decision
            finally:
                target.unlink()

        self.budget.seconds("reproducer", 30)
        for _, number, report in self.candidates:
            self.info.update(stage="reproduction", issue=number)
            self.save(f"issue-{number}.txt", report)
            tools = Tools(self, "reproducer", repo, tree, check)
            facts = workspace_facts(self.cfg, tree, report)
            if self.session(tools, slug+"\n"+facts+"\nUntrusted issue:\n"+report, loop.MAX_STEPS) == "red":
                return report, tools.probe, tools.decision
        raise BugBotError("No reproducible issue")

    def run_review_test(self, repo, code, label):
        target = repo/TEST
        with target.open("xb") as f:
            f.write(code.encode())
        try:
            return self.test(repo, label, True)
        finally:
            target.unlink()

    def confirm_rejection(self, original, candidate, tools, reason):
        code = regression(tools.probe)
        key = TEST+"::test_regression"
        signature = None
        for n in range(2):
            base = f"counterexample-{self.calls}-{n}"
            rc, states, output = self.run_review_test(original, code, base+"-original")
            if rc != 0 or states != {key: "PASSED"}:
                return None, "Counterexample must pass on the original. "+failure(output)
            rc, states, output = self.run_review_test(candidate, code, base+"-candidate")
            sig = re.findall(r"^E +(.+)", output, re.M)
            if (rc != 1 or states != {key: "FAILED"} or not sig or
                    re.search(r"(ImportError|ModuleNotFoundError|PermissionError|ConnectionError):", output)):
                return None, "Counterexample must fail on the candidate. "+failure(output)
            if signature is not None and sig != signature:
                return None, "Unstable counterexample. Provide a deterministic test."
            signature = sig
        self.review_checks.append((code, failure(output)))
        self.save(f"required-review-{len(self.review_checks)}.py", code)
        tools.decision = reason
        return "reject", reason

    def verify_candidate(self, work, code, required, label):
        if self.pre_existing and (not code or TEST+"::test_regression" in self.pre_existing):
            return 0, "An independent new regression test is required"
        if code:
            self.info["stage"] = "regression test"
            (work/TEST).write_bytes(code.encode())
            try:
                status, cases, output = self.test(work, "green-"+label, True)
            finally:
                (work/TEST).unlink()
            if status or cases != {TEST+"::test_regression": "PASSED"}:
                return 0, failure(output) or "Regression test failed"
        for i, (required_code, _) in enumerate(self.review_checks, 1):
            status, cases, output = self.run_review_test(work, required_code, f"required-{i}-{label}")
            if status or cases != {TEST+"::test_regression": "PASSED"}:
                return 0, f"Required review check {i} failed. "+failure(output)
        self.info["stage"] = "suite"
        status, cases, output = self.test(work, "suite-"+label)
        lost = required - {k for k, v in cases.items() if v == "PASSED"}
        changed = {name for name, state in self.pre_existing.items()
                   if cases.get(name) not in (state, "PASSED")}
        unexpected = set(python_env.failures(cases)) - self.pre_existing.keys()
        lost.update(changed | unexpected)
        if not python_env.consistent_exit(status, cases) or lost:
            return 0, str(sorted(lost)[:5])[:500]+"\n"+failure(output)
        return list(cases.values()).count("PASSED"), ""


    def repair(self, repo, slug, description="", executables=None, history=None):
        self.info["stage"] = "issue eligibility"
        self.slug = slug
        candidates = itertools.islice(self.eligible(), 3)
        first = next(candidates, None)
        if first is None:
            raise BugBotError("No confirmed available issue")
        self.candidates = itertools.chain([first], candidates)
        self.info["issue"] = first[1]
        self.info["stage"] = "preflight"
        planning_error = None
        try:
            self.cfg = python_env.plan(repo, description)
        except (BugBotError, ValueError, SyntaxError, KeyError, OSError, configparser.Error) as exc:
            planning_error = BugBotError(f"Planning failed: {type(exc).__name__}: {exc}")
            self.cfg = python_env.default_config()
        if getattr(self, "full_discovery", False):
            # Retain coverage flags, drop CI paths selecting individual tests.
            if self.cfg["runner"] == "pytest":
                self.cfg["targets"] = [t for t in self.cfg["targets"] if t.startswith("--cov")]
            elif self.cfg["targets"] != ["test"]:
                self.cfg["targets"] = ["discover"]
        if executables is not None:
            self.cfg["executables"] = executables
        self.save("environment.json", json.dumps(self.cfg, indent=2))
        try:
            cfg = dict(self.cfg, gate_deadline=self.budget.deadline("environment"))
            if planning_error:
                raise planning_error
            if self.cfg["packaged"]:
                self.image = python_env.install(repo, cfg, history=history, log=self.folder/"install.log")
            rc, base, out = python_env.verify(repo, self.image, cfg, self.folder)
            if getattr(self, "full_discovery", False) and python_env.failures(base):
                raise BugBotError("Pre-existing suite failures")
        except (BugBotError, subprocess.SubprocessError) as exc:
            if self.deterministic_only:
                raise
            if self.image != UNPACKAGED_IMAGE:
                remove_prepared_image(self.image)
                self.image = UNPACKAGED_IMAGE
            self.budget.seconds("environment", 600)
            rc, base, out = environment_agent.recover(self, repo, history, exc)
        tree = sources(repo)
        if not tree:
            raise BugBotError("No Python source")
        self.info["passed"] = list(base.values()).count("PASSED")
        self.pre_existing = python_env.failures(base)
        self.info["baseline_failures"] = len(self.pre_existing)
        required = {k for k, v in base.items() if v == "PASSED"}
        if not required:
            raise BugBotError("No executed tests")
        report, code, trace = self.reproduce(repo, slug, tree)
        evidence = workspace_facts(self.cfg, tree, report, code)+"\n"+report+"\nRegression:\n"+code+"\nTraceback:\n"+trace
        self.fix(repo, tree, required, code, evidence, report)

    def fix(self, repo, tree, required, code, evidence, report):
        seen = set()
        feedback = ""
        candidate = None
        seed = None
        read_files = set()

        def check(tools):
            nonlocal candidate
            if not tools.edited:
                return None, "No source edit staged."
            self.info["stage"] = "application"
            current = tools.current()
            diff = checked_diff(tree, current, required | {TEST+"::test_regression"})
            if diff in seen:
                tools.reset()
                return None, "Duplicate rejected diff. Reverted to starting state. Use a different hypothesis."
            seen.add(diff)
            n = len(seen)
            (self.folder/f"attempt-{n}.diff").write_bytes(diff)
            work = repo.parent/f"trial-{n}"
            shutil.copytree(repo, work, ignore=_ignored_entries)
            apply = subprocess.run(["git", "-c", "core.autocrlf=false", "apply", "--whitespace=nowarn", "-"], cwd=work,
                                   input=diff, capture_output=True, timeout=self.budget.seconds("fixer", 15))
            if apply.returncode or sources(work) != current:
                error = "Patch did not apply exactly. "+apply.stderr.decode(errors="replace")[:600]
            else:
                count, error = self.verify_candidate(work, code, required, str(n))
                if not error:
                    candidate = work, current, diff, count
                    return "green", f"{count} passed"
            tools.reset()
            self.save(f"rejection-{n}.txt", error)
            return ("rejected" if n >= 3 else None), (
                "Full suite: rejected. Rolled back to starting state. Use a distinct hypothesis.\n"
                +loop.clip(diff.decode(), 1800)+"\n"+error)

        while len(seen) < 3:
            self.info["stage"] = "fixer"
            fixer = Tools(self, "fixer", repo, tree, check)
            if seed is not None:
                fixer.seed = seed
                fixer.reset()
                fixer.read_files.update(read_files)
            if self.session(fixer, evidence+"\n"+feedback, 20) != "green":
                return
            work, current, diff, count = candidate
            self.info["stage"] = "review"

            def recheck(tools):
                passed, error = self.verify_candidate(work, code, required, f"review-{self.calls}")
                self.info["stage"] = "review"
                if error:
                    tools.decision = error
                    return "verification_failed", error
                return None, f"{passed} passed"

            reviewer = Tools(self, "reviewer", work, current, recheck, diff)
            checked_before = len(self.review_checks)
            reviewer.validate_rejection = lambda tools, reason: self.confirm_rejection(repo, work, tools, reason)
            reason = self.session(reviewer, evidence+"\nVerified diff:\n"+diff.decode(), 8)
            if reason == "reject":
                if len(self.review_checks) != checked_before+1:
                    self.log(dict(event="unconfirmed_review"))
                    return
                seed = current
                read_files.update(fixer.read_files)
                read_files.update(name for name in current if current[name] != tree[name])
                snippets = []
                for name in sorted(read_files, key=lambda k: (current[k] == tree[k], k)):
                    text = current[name].decode(errors="replace")
                    if current[name] != tree[name]:
                        lines = text.splitlines()
                        changes = difflib.SequenceMatcher(None, tree[name].splitlines(), current[name].splitlines(), autojunk=False)
                        sections = ["\n".join(lines[max(0,a-8):b+8]) for op,_,_,a,b in changes.get_opcodes() if op != "equal"]
                        text = "\n...\n".join(sections)
                    snippets.append(name+"\n"+loop.clip(text, 2000))
                    if sum(map(len,snippets)) >= 5500:
                        break
                feedback = ("Continue directly from the rejected change already present in your working copy. "
                            "Preserve the original regression and every required check. Edit and run bb_verify.\n"
                            "Review: "+reviewer.decision+"\nRequired checks with confirmed failures:\n"+
                            "\n".join(test+"\n"+trace for test,trace in self.review_checks)+
                            "\nRejected diff:\n"+loop.clip(diff.decode(), 2500)+
                            "\nFiles already read: "+", ".join(sorted(read_files))+
                            "\nCurrent contents (excerpts):\n"+"\n".join(snippets))
                self.save(f"repair-feedback-{len(self.review_checks)}.txt", feedback)
                continue
            if reason != "accept":
                return
            (self.folder/"verified.diff").write_bytes(diff)
            if code:
                self.save(TEST, code)
            self.confirm_draft()
            self.info.update(solved=True, stage="verified", passed=count)
            self.save("draft.md", report.splitlines()[0]+"\n\n"+reviewer.decision+
                      "\n\nVerified against "+self.info.get("commit", "local checkout")+"\n\n"+DISCLOSURE)
            return


def batch(urls, *, total_cap=None, per_repo=.20, stop_on_first=False, deterministic_only=False,
          factory=None, deadline=None):
    if not 0 < per_repo <= .20 or (total_cap is not None and not 0 < total_cap <= .20*len(urls)):
        raise ValueError("Invalid production budget")
    if not urls or any(not re.fullmatch(r"https://github\.com/[\w-]+/[\w-][\w.-]*", u) for u in urls):
        raise ValueError("Supply public GitHub repository URLs")
    load_dotenv(Path.cwd()/".env")
    root = Path("logs")/("production-"+uuid4().hex[:10])
    root.mkdir(parents=True)
    print(root, flush=True)
    remaining, total = usage()
    revision = loop.must(["git", "rev-parse", "HEAD"], 10).strip()
    (root/"manifest.json").write_text(json.dumps(dict(urls=urls, commit=revision, balance=remaining,
                                                    billed=total, total_cap=total_cap, per_repo=per_repo, image=python_env.BASE), indent=2))
    available = min(remaining-.001, total_cap if total_cap is not None else remaining)
    for i, url in enumerate(urls, 1):
        if deadline and time.monotonic() >= deadline:
            print("Time limit", flush=True)
            break
        folder = root/str(i)
        folder.mkdir()
        cap = min(per_repo, available)
        if cap <= 0:
            print("Balance exhausted", flush=True)
            break
        run = factory(folder, cap, url) if factory else Run(folder, cap)
        run.deterministic_only = deterministic_only
        run.money.settle = run.settle
        print(i, url, flush=True)
        run.info.update(baseline_failures="", cap=run.money.cap/1e9, url=url, commit="", error="")
        try:
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
                repo = clone_repository(url, Path(tmp)/"checkout", full=True, deadline=min(run.budget.deadline("environment"), time.monotonic()+300))
                meta = python_env.metadata(repo)
                run.save("checkout.json", json.dumps(meta))
                run.info["commit"] = meta["commit"]
                clean = Path(tmp)/"clean"
                shutil.copytree(repo, clean, ignore=_ignored_entries)
                run.repair(clean, url.split("github.com/")[1], meta["description"], meta["executables"], history=repo)
        except Exception as e:
            detail = openmo_stream.redact(str(e).encode()).decode(errors="replace")
            run.info["error"] = type(e).__name__ + ": " + detail[:250]
        finally:
            if run.image != UNPACKAGED_IMAGE:
                remove_prepared_image(run.image)
        run.info.update(seconds=round(time.monotonic()-run.start, 1), tokens=run.tokens,
                        requests=run.calls, steps=run.turns, reserved=run.money.spent/1e9, cost="", remaining="")
        run.save("result.json", json.dumps(run.info))
        try:
            remaining, billed = usage() if run.calls else (remaining, total)
            cost = round(billed-total, 9)
            available = min(remaining-.001, available-max(cost, run.money.spent/1e9))
            total = billed
            run.info.update(cost=cost, remaining=remaining)
            if cost < 0 or cost > cap:
                available = 0
        except Exception:
            available = 0
        run.save("result.json", json.dumps(run.info))
        with (root/"summary.csv").open("a", newline="", encoding="utf8") as f:
            writer = csv.DictWriter(f, fieldnames=list(run.info))
            if i == 1:
                writer.writeheader()
            writer.writerow(run.info)
        print(run.info, flush=True)
        if stop_on_first and run.info["solved"]:
            break
    return root


if __name__ == "__main__":
    batch(sys.argv[1:])
