"""Offline Python dev localization. Keep reference metadata out of inference."""

import argparse
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace

from bugbot.agents.repair_tools import RepairTools, visible
from bugbot.bench import load_tasks
from bugbot.execution.sandbox import run_in_sandbox
from bugbot.repository.hypotheses import investigate
from bugbot.repository.inspector import inspect_repository
from bugbot.repository.localize import seed
from bugbot.repository.manager import clone_repository
from bugbot.repository.scan import _test_failures


def windows(root, row, runtime=None, *, rerank=False, hypotheses=False):
    files = {
        item.path: (root / item.path).read_text(encoding="utf8", errors="replace")
        for item in inspect_repository(root)
        if visible(root, item.path)
    }
    cfg = SimpleNamespace(max_attempts=3, prompt_budget_chars=24000)
    tools = RepairTools(root, files, [], "", row["output"], [], cfg, [], 0)
    args = {} if runtime is None else {"runtime": runtime}
    leads = investigate(files, runtime) if hypotheses else []
    selected = seed(tools, row["output"], row["tests"], rerank=rerank, leads=leads, **args)
    return {
        "windows": selected,
        "lines": sorted(tools.seen),
        **({"lead_count": len(leads)} if hypotheses else {}),
    }


def collect(root, task, args, base):
    result = run_in_sandbox(args.image, ["sh", "-c", task["test"]], root, timeout=60)
    status, tests = _test_failures("python", result)
    row = {
        "status": status,
        "tests": tests,
        "seconds": round(result.duration_s, 2),
        "output": (result.stdout + "\n" + result.stderr)[-8000:],
    }
    if status == "test_failures" and all(n.split("::")[0] in task["test_files"] for n in tests):
        row["static"] = windows(root, row)
    else:
        row["excluded"] = True
    base.write_text(json.dumps(row), encoding="utf8")
    print(task["id"], status, len(tests), row["seconds"], flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--hypotheses", action="store_true")
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--image", required=True)
    parser.add_argument(
        "--rerank", action="store_true", help="Evaluate experimental window replacement"
    )
    parser.add_argument("--image-map", type=Path, help="Optional task to prepared image map")
    parser.add_argument("phase", choices=["baseline", "trace", "deep", "score", "compare"])
    args = parser.parse_args()
    if args.hypotheses and (args.phase != "compare" or args.rerank):
        parser.error("--hypotheses requires compare without --rerank")
    args.out.mkdir(parents=True, exist_ok=True)
    tasks = [
        t for t in load_tasks(Path("benchmarks/manifest.json"), "dev") if t["language"] == "python"
    ]
    if args.phase in {"score", "compare"}:
        return score(tasks, args)
    images = json.loads(args.image_map.read_bytes()) if args.image_map else {}
    default_image = args.image
    for t in tasks:
        args.image = images.get(t["id"], default_image)
        base = args.out / (t["id"] + ".base.json")
        traced = args.out / (t["id"] + (".deep.json" if args.phase == "deep" else ".trace.json"))
        if (base if args.phase == "baseline" else traced).exists():
            continue
        with tempfile.TemporaryDirectory() as tmp:
            root = clone_repository(
                t["repo"],
                Path(tmp),
                parent_commit=t["parent_commit"],
                fix_commit=t["fix_commit"],
                test_files=t["test_files"],
                snapshot_cache=args.cache / t["id"],
            )
            if args.phase == "baseline":
                collect(root, t, args, base)
            else:
                trace(root, t, args, base, traced)


def trace(root, t, args, base, traced):
    import shlex

    from bugbot.execution.runtime import capture

    row = json.loads(base.read_bytes())
    if row.get("excluded"):
        return
    command = shlex.split(t["test"])
    if command[0] == "PYTHONDONTWRITEBYTECODE=1":
        command = command[1:]
    report = capture(args.image, root, command, row["tests"])
    if args.phase == "trace":
        # Same-run ablation option. For wall-clock comparisons run trace from
        # the original checkout, as documented in the evaluation report.
        report.pop("links", None)
    traced.write_text(json.dumps(report), encoding="utf8")
    print(t["id"], report["status"], report.get("controls"), report.get("seconds"), flush=True)


def references(task, cache):
    """Scoring only. Discard all patch text, keep old-side hunk coordinates."""
    import re
    import subprocess

    from bugbot.patches.edit import _is_test_path

    patch = subprocess.check_output(
        [
            "git",
            "--git-dir",
            str(cache),
            "diff",
            "--no-ext-diff",
            "--no-textconv",
            "--no-renames",
            "--unified=0",
            task["parent_commit"],
            task["fix_commit"],
            "--",
            "*.py",
        ]
    )
    changed, insertions = set(), set()
    path = None
    for line in patch.decode("utf8", "replace").splitlines():
        if line.startswith("diff --git "):
            path = None
        elif line.startswith("--- a/") and path is None:
            p = line[6:]
            if p not in task["test_files"] and not _is_test_path(Path(p)):
                path = p
        elif path and line.startswith("@@ "):
            match = re.match(r"@@ -(\d+)(?:,(\d+))? ", line)
            if not match:
                continue
            n, count = int(match[1]), int(match[2] or 1)
            changed.update((path, i) for i in range(n, n + count))
            if count == 0:
                insertions.add((path, max(1, n)))
    return changed, insertions


def score(tasks, args):
    predictions = []
    for task in tasks:
        tid = task["id"]
        row = json.loads((args.out / (tid + ".base.json")).read_bytes())
        if row.get("excluded"):
            print(tid, "excluded", row["status"])
            continue
        runtime = json.loads((args.out / (tid + ".trace.json")).read_bytes())
        with tempfile.TemporaryDirectory() as tmp:
            root = clone_repository(
                task["repo"],
                Path(tmp),
                parent_commit=task["parent_commit"],
                fix_commit=task["fix_commit"],
                test_files=task["test_files"],
                snapshot_cache=args.cache / tid,
            )
            baseline = windows(root, row)
            assert json.loads(json.dumps(baseline)) == row["static"], "static baseline drift"
            traced = windows(root, row, runtime)
            if args.phase == "compare":
                if runtime.get("links"):
                    raise ValueError(
                        "Baseline contains deep observations. Use a new output directory."
                    )
                baseline = traced
                previous = runtime
                runtime = json.loads((args.out / (tid + ".deep.json")).read_bytes())
                if (
                    previous.get("status") != "ok"
                    or runtime.get("status") != "ok"
                    or any(
                        previous.get(field) != runtime.get(field)
                        for field in ("controls", "failures")
                    )
                ):
                    print(tid, "trace mismatch", previous["status"], runtime["status"])
                    continue
                runtime["previous_seconds"] = previous["seconds"]
                if not runtime.get("links"):
                    raise ValueError("No deep observations for " + tid)
                traced = windows(root, row, runtime, rerank=args.rerank)
                if args.hypotheses:
                    baseline = traced
                    traced = windows(root, row, runtime, hypotheses=True)
                    runtime["previous_seconds"] = runtime["seconds"]
        predictions.append((task, baseline, traced, runtime))
    results = []
    for task, before, after, runtime in predictions:
        tid = task["id"]
        changed, added = references(task, args.cache / tid)
        limit = min(len(before["lines"]), len(after["lines"]))

        def metrics(candidate, limit=limit, changed=changed, added=added):
            available = set(map(tuple, candidate["lines"]))
            # Crop only the tail, preserving the order in which windows reach the agent.
            ordered = dict.fromkeys(
                (a["path"], n)
                for a in candidate["windows"]
                for n in range(max(1, a["line"] - 5), a["line"] + 13)
                if (a["path"], n) in available
            )
            assert available == ordered.keys()
            shown = set(list(ordered)[:limit])
            return {
                "visible": len(shown),
                "old": len(changed & shown),
                "insert": len(added & shown),
                "windows": len(candidate["windows"]),
            }

        entry = {
            "id": tid,
            "changed": len(changed),
            "inserts": len(added),
            "static": metrics(before),
            "traced": metrics(after),
            "seconds": runtime.get("seconds"),
            "previous_seconds": runtime.get("previous_seconds"),
            "status": runtime["status"],
        }
        if args.hypotheses:
            entry["lead_count"] = after["lead_count"]
        results.append(entry)
        print(
            tid,
            len(changed),
            len(added),
            *(list(entry[key].values()) for key in ("static", "traced")),
        )
    for key in ("static", "traced"):
        print(
            ({"static": "previous", "traced": "deep"}[key] if args.phase == "compare" else key),
            "old hits",
            sum(bool(r[key]["old"]) for r in results),
            "any hits",
            sum(bool(r[key]["old"] + r[key]["insert"]) for r in results),
            "old lines",
            sum(r[key]["old"] for r in results),
            "of",
            sum(r["changed"] for r in results),
            "shown",
            sum(r[key]["visible"] for r in results),
        )
    if args.phase == "compare":
        results = [
            {
                ("previous" if k == "static" else "deep" if k == "traced" else k): v
                for k, v in r.items()
            }
            for r in results
        ]
    name = "comparison.json" if args.phase == "compare" else "metrics.json"
    if args.rerank:
        name = "reranked.json"
    if args.hypotheses:
        name = "hypotheses.json"
    (args.out / name).write_text(json.dumps(results, indent=2), encoding="utf8")


if __name__ == "__main__":
    main()
