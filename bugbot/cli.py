"""Command-line interface for the modular Bug-Bot package.

Examples:
    python -m bugbot --help
    python -m bugbot inspect .
    python -m bugbot languages .
    python -m bugbot run https://github.com/owner/repo "fix the bug" \
        --test-command "python -m pytest -q" --expected-failure "AssertionError"
    python -m bugbot run <repo> "<issue>" --test-command "..." \
        --expected-failure "..." --publish-pr
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

from bugbot import __version__
from bugbot.core.config import Settings
from bugbot.core.errors import BugBotError
from bugbot.core.orchestrator import Orchestrator
from bugbot.repository.inspector import inspect_repository
from bugbot.repository.language import detect_languages


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="bugbot", description="Bug-Bot: reproduce a bug, generate a verified patch, and optionally open a pull request.")
    parser.add_argument("--version", action="version", version=f"bugbot {__version__}")
    sub = parser.add_subparsers(dest="command")

    run = sub.add_parser("run", help="clone a repository, reproduce the bug and generate a verified fix")
    run.add_argument("repo_url", help="Git repository URL (or local path) to clone")
    run.add_argument("description", help="description of the bug to fix")
    run.add_argument("--test-command", required=True, help="command that reproduces the bug, run inside the sandbox")
    run.add_argument("--expected-failure", required=True, help="text that must appear in the failing test output before the fix")
    run.add_argument("--image", default="python:3.12-slim", help="Docker image for the sandbox (default: python:3.12-slim)")
    run.add_argument("--publish-pr", action="store_true", help="after a verified fix, commit it to a new branch and open a pull request (requires the gh CLI)")
    run.add_argument("--pr-base", default="main", help="base branch for the pull request (default: main)")

    auto = sub.add_parser("auto", help="Reproduce and repair from a GitHub URL using OpenMo")
    auto.add_argument("repo_url")

    repair = sub.add_parser("repair", help="find and repair a reproduced bug from a repository URL")
    repair.add_argument("repo_url", help="Public HTTPS GitHub repository")

    scan = sub.add_parser("scan", help="discover reproducible test failures without a model")
    scan.add_argument("repo_url", help="Public HTTPS GitHub repository")
    scan.add_argument("--language", choices=("python", "javascript", "go"))
    scan.add_argument("--timeout", type=int, choices=range(30, 601), default=300,
                      metavar="30-600", help="Scan time budget in seconds")

    inspect_cmd = sub.add_parser("inspect", help="list the source files Bug-Bot would consider in a local checkout")
    inspect_cmd.add_argument("path", nargs="?", default=".", help="repository path (default: current directory)")

    sub.add_parser("smoke", help="one small live model call: streaming, usage, cost")
    bench = sub.add_parser("bench", help="run the benchmark and report solve rate/cost/time")
    bench.add_argument("--split", default="dev", choices=["dev", "holdout", "all"])
    bench.add_argument("--results", help="New results JSONL path, or existing path with --resume")
    bench.add_argument("--resume", action="store_true")
    bench.add_argument("--snapshot-root", type=Path, help="Use locally cached, pinned Git objects")
    bench.add_argument("--tasks", default="",
                       help="comma-separated task ids to run, in order")
    bench.add_argument("--limit", type=int, default=0,
                       help="run at most this many tasks")
    bench.add_argument("--language", default="",
                       help="only tasks in this language")
    resume = sub.add_parser("resume", help="show or continue a saved run")
    resume.add_argument("run_id")
    lang = sub.add_parser("languages", help="detect programming languages in a local checkout")
    lang.add_argument("path", nargs="?", default=".", help="repository path (default: current directory)")
    return parser


def _report_error(exc: Exception) -> None:
    """Print a clean error; in GitHub Actions also emit a public annotation.

    Actions logs need sign-in, but annotations are visible on the run page,
    so a failing smoke/CI run shows its reason without opening the log.
    Secret-looking tokens are redacted before anything is printed.
    """
    message = re.sub(r"nvapi-[A-Za-z0-9_-]+", "nvapi-***", str(exc))
    message = re.sub(r"(?i)bearer\s+\S+", "Bearer ***", message)
    print(f"error: {message}", file=sys.stderr)
    if os.getenv("GITHUB_ACTIONS") == "true":
        escaped = message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        print(f"::error title=Bug-Bot error::{escaped[:500]}")


def _require_directory(path: str) -> Path:
    root = Path(path)
    if not root.is_dir():
        raise BugBotError(f"not a directory: {path}")
    return root


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 2
    try:
        if args.command == "auto":
            from bugbot.core.auto import auto_repair
            report = auto_repair(args.repo_url)
            print(json.dumps(report, indent=2))
            return 0 if report["status"] in {"verified", "no_reproduced_failure"} else 1
        if args.command == "repair":
            from bugbot.core.repo_repair import repair_repository

            report = repair_repository(args.repo_url, Settings.from_env())
            print(json.dumps(report, indent=2))
            return 0 if report["status"] in {"verified", "no_reproduced_failure"} else 1
        if args.command == "scan":
            from bugbot.repository.scan import scan_repository

            report = scan_repository(args.repo_url, language=args.language, timeout=args.timeout)
            print(json.dumps(report, indent=2))
            conclusive = {"tests_passed", "reproduced"}
            return 0 if all(result["status"] in conclusive for result in report["results"]) else 1
        if args.command == "inspect":
            root = _require_directory(args.path)
            files = inspect_repository(root)
            for name in files:
                print(getattr(name, "path", name))
            print(f"{len(files)} file(s)", file=sys.stderr)
            return 0
        if args.command == "languages":
            root = _require_directory(args.path)
            languages = detect_languages(root)
            print(", ".join(languages) if languages else "no known languages detected")
            return 0
        if args.command == "smoke":
            from bugbot.models.gateway import create_gateway
            settings = Settings.from_env()
            gateway = create_gateway(settings)
            response = gateway.complete("Reply with exactly: OK")
            print(json.dumps({
                "model": response.model, "content": response.content[:100],
                "finish_reason": response.finish_reason,
                "prompt_tokens": response.prompt_tokens,
                "completion_tokens": response.completion_tokens,
                "total_tokens": response.total_tokens,
                "cost_usd": gateway.budget.spent_usd if gateway.budget else None,
                "call_log": gateway.call_log,
            }, indent=2, default=str))
            if os.getenv("GITHUB_ACTIONS") == "true":
                cost = gateway.budget.spent_usd if gateway.budget else None
                print("::notice title=Bug-Bot smoke::"
                      f"model={response.model} "
                      f"finish_reason={response.finish_reason} "
                      f"prompt_tokens={response.prompt_tokens} "
                      f"completion_tokens={response.completion_tokens} "
                      f"total_tokens={response.total_tokens} "
                      f"cost_usd={cost}")
            return 0
        if args.command == "bench":
            from bugbot.bench import load_tasks, run_bench, select_tasks
            os.environ.setdefault("BUGBOT_MAX_ATTEMPTS", "3")
            os.environ.setdefault("BUGBOT_REQUEST_TIMEOUT", "60")
            os.environ.setdefault("BUGBOT_MODEL_MAX_TOKENS", "10000")
            settings = Settings.from_env()
            tasks = select_tasks(
                load_tasks(Path("benchmarks/manifest.json"), args.split),
                ids=[t.strip() for t in args.tasks.split(",") if t.strip()],
                limit=args.limit or None,
                language=args.language or None)
            print(f"bench: {len(tasks)} task(s), model {settings.model}")
            from uuid import uuid4

            if args.resume and not args.results:
                raise ValueError("--resume requires --results.")
            results = Path(args.results) if args.results else Path(
                f"logs/benchmarks/run-{uuid4().hex}.jsonl"
            )
            metadata = {
                name: getattr(settings, name) for name in (
                    "provider", "model", "base_url", "max_attempts", "max_cost_usd",
                    "request_timeout_s", "model_max_tokens", "model_retries",
                    "prompt_budget_chars",
                )
            }
            print(f"Results file: {results}")
            summary = run_bench(lambda: Orchestrator(settings), tasks, results,
                                resume=args.resume, settings_metadata=metadata,
                                snapshot_root=args.snapshot_root)
            print(json.dumps(summary, indent=2))
            if os.getenv("GITHUB_ACTIONS") == "true":
                print("::notice title=Bug-Bot bench::"
                      f"model={settings.model} tasks={summary['tasks']} "
                      f"solved={summary['solved']} "
                      f"solve_rate={summary['solve_rate']} "
                      f"total_cost_usd={summary['total_cost_usd']} "
                      f"median_seconds={summary['median_seconds']}")
                if results.exists():
                    for line in results.read_text().splitlines():
                        if line.strip():
                            row = json.loads(line)
                            print("::notice title=Bug-Bot bench task::"
                                  f"{row['task_id']} solved={row['solved']} "
                                  f"cost_usd={row['cost_usd']} "
                                  f"tokens={row['tokens']} "
                                  f"seconds={row['seconds']} "
                                  f"phases={row.get('phases', {})} "
                                  f"reason={str(row['reason'])[:150]}")
            return 0
        if args.command == "resume":
            from bugbot.storage.state import RunStateStore
            settings = Settings.from_env()
            state = RunStateStore.load(settings.workspace_root / "runs-state", args.run_id)
            print(json.dumps(state, indent=2, default=str))
            if state.get("status") == "completed":
                return 0
            inputs = state["inputs"]
            record = Orchestrator(settings).run(
                inputs["repository"], inputs["description"],
                inputs["test_command"], inputs["image"],
                expected_failure=inputs.get("expected_failure"))
            print(json.dumps(record, indent=2, default=str))
            return 0
        if args.command == "run":
            settings = Settings.from_env()
            record = Orchestrator(settings).run(args.repo_url, args.description, args.test_command, args.image, expected_failure=args.expected_failure, publish_pr=args.publish_pr, pr_base=args.pr_base)
            print(json.dumps(record, indent=2, default=str))
            if record.get("pull_request_error"):
                print(f"error: fix verified but pull request failed: {record['pull_request_error']}", file=sys.stderr)
                return 1
            return 0 if record.get("status") == "completed" else 1
    except BugBotError as exc:
        _report_error(exc)
        return 2
    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
