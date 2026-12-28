"""Prepare pinned dev tasks, then verify reproduction and upstream controls without a model."""
import argparse
import json
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import simple_loop as loop
from bugbot.bench import load_tasks
from bugbot.repository.manager import clone_repository


TASKS = (
    "js-dayjs-dad46e6", "js-lodash-879aaa9", "js-node-semver-046da7f", "js-slugify-8d8c538",
    "js-body-parser-2322e11", "js-cookie-e100428", "js-range-parser-f4bf173",
    "js-debug-cac39b1", "js-commander-a6bcd2e", "go-go-humanize-40736da",
    "go-go-version-c6a3b57", "go-mapstructure-edc5649", "go-mux-976b536", "go-schema-8285576",
)
FLAGS = ["--cap-drop", "ALL", "--security-opt", "no-new-privileges",
         "--cpus", "2", "--memory", "2g", "--pids-limit", "256"]


def docker(*args, timeout=90):
    return loop.must(["docker", *args], timeout).strip()


def cache_image(task, root, dest):
    # Install from manifests only. No checkout, tests, Git credentials or repo hooks in this layer.
    manifests = ["package.json", "package-lock.json", "npm-shrinkwrap.json"]
    go = task["language"] == "go"
    if go:
        manifests = ["go.mod", "go.sum"]
    tag = "bb-deps-" + uuid4().hex
    command = "go mod download" if go else (
        "npm install --ignore-scripts --legacy-peer-deps --no-audit --no-fund "
        "--fetch-retries=1 --fetch-timeout=30000")
    extras = loop.extra_test_dependencies(root, task)
    if extras:
        command += " --no-save " + " ".join(extras)
    try:
        docker("create", "--name", tag, "--pull=never", *FLAGS, "-w", loop.WORKSPACE,
               task["image"], "sh", "-c", command)
        for name in manifests:
            source = root / name
            if source.is_file() and not source.is_symlink():
                docker("cp", str(source), f"{tag}:/workspace/{name}")
        docker("start", "-a", tag, timeout=360)
        if docker("inspect", "--format", "{{.State.ExitCode}}", tag) != "0":
            raise RuntimeError("Dependency installation failed before image creation")
        image = docker("commit", tag, "bugbot-offline:" + task["id"], timeout=180)
        (dest / "image").write_text(image)
    finally:
        subprocess.run(["docker", "rm", "-f", tag], capture_output=True, timeout=30)


def checkout(task, dest, snapshots):
    root = clone_repository(task["repo"], dest, parent_commit=task["parent_commit"],
                            fix_commit=task["fix_commit"], test_files=task["test_files"],
                            snapshot_cache=snapshots / task["id"])
    return root


def prepare(task, dest, snapshots):
    dest.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as temp:
        root = checkout(task, Path(temp), snapshots)
        cache_image(task, root, dest)


def check(task, dest, snapshots):
    image = (dest / "image").read_text().strip()
    env = loop.prepared_env(image)
    row = {"task": task["id"], "image": image, "verified": False}
    with tempfile.TemporaryDirectory() as temp:
        root = checkout(task, Path(temp), snapshots)
        tree = Path(temp) / "input-copy"
        shutil.copytree(root, tree, symlinks=True, ignore=shutil.ignore_patterns(".git", "node_modules"))
        tests = {n: (tree/n).read_bytes() for n in task["test_files"]}
        def stage(which, source):
            tag = "bb-check-" + uuid4().hex
            try:
                docker("run", "-d", "--pull=never", "--network", "none", "--name", tag,
                       *FLAGS, *env, image, "sleep", "300")
                docker("cp", str(source) + "/.", tag + ":/workspace")
                if which == "agent":
                    records = []
                    ok = loop.preflight(task, tag, records.append)
                    result = records[-1]
                    code, out = result["exit"], result["output"]
                else:
                    code, out = loop.sh(["docker", "exec", tag, "timeout", "120", "sh", "-c",
                                         loop.check_command(task)], 130)
                    ok = loop.verified(task, code, out)
                (dest / (which + ".log")).write_text(out, encoding="utf-8")
                return code, out, ok
            finally:
                subprocess.run(["docker", "rm", "-f", tag], capture_output=True, timeout=30)
        code, out, _ = stage("baseline", tree)
        names = loop.named_failures(task, code, out)
        green = loop.named_passes(task, code, out)
        row["baseline"] = task["baseline"] = names
        row["previously_passed"] = len(green)
        if not names:
            return dict(row, stage="baseline", exit=code)
        code, out, match = stage("agent", tree)
        if not match or green != task["passing"]:
            return dict(row, stage="agent", exit=code)
        # Upstream control runs after destroying the agent, in a separate container.
        fixed = Path(temp) / "upstream-checkout"
        subprocess.run(["git", "-C", str(root), "-c", "core.eol=lf", "worktree", "add", "--detach", "-q",
                        str(fixed), task["fix_commit"]],
                       timeout=60, check=True, capture_output=True)
        if any((fixed/n).read_bytes() != data for n, data in tests.items()):
            return dict(row, stage="test_integrity")
        upstream = Path(temp) / "fixed-copy"
        shutil.copytree(fixed, upstream, symlinks=True, ignore=shutil.ignore_patterns(".git", "node_modules"))
        code, out, verified = stage("upstream", upstream)
        row.update(stage="verified" if verified else "upstream", verified=verified, exit=code,
                   passing_after=len(loop.named_passes(task, code, out)))
        return row


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--prepare", action="store_true", help="Install dependencies before offline tests")
    parser.add_argument("--output", type=Path, default=Path("logs/lang10"))
    parser.add_argument("--snapshots", type=Path, default=Path("logs/snapshots"))
    parser.add_argument("ids", nargs="*")
    args = parser.parse_args()
    dev = {t["id"]: t for t in load_tasks(Path("benchmarks/manifest.json"), "dev")}
    chosen = args.ids or TASKS
    if not set(chosen) <= set(TASKS) or not set(chosen) <= dev.keys():
        parser.error("Select only supported dev IDs")
    def run(tid):
        task = dev[tid].copy()
        dest = args.output / tid
        dest.mkdir(parents=True, exist_ok=True)
        try:
            if args.prepare:
                prepare(task, dest, args.snapshots.resolve())
            result = check(task, dest, args.snapshots.resolve())
        except Exception as exc:
            result = dict(task=tid, verified=False, stage="error", error=str(exc)[-500:])
        (dest / "result.json").write_text(json.dumps(result, indent=2))
        print(tid, result["stage"], len(result.get("baseline", [])), flush=True)
        return result["verified"]
    with ThreadPoolExecutor(2) as pool:
        return 0 if all(list(pool.map(run, chosen))) else 1


if __name__ == "__main__":
    raise SystemExit(main())
