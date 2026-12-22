"""Check one benchmark bug: its test must FAIL before the fix and PASS after.
Usage: python validate.py tasks/<name>.json
"""
import json, shutil, subprocess, sys, tempfile, uuid
from pathlib import Path

RUNS = 3
SETUP_TIMEOUT = 1200
TEST_TIMEOUT = 600


def sh(cmd, cwd=None, timeout=600):
    """Run a command, return (exit_code, output)."""
    try:
        p = subprocess.run(cmd, cwd=cwd, timeout=timeout, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, encoding="utf-8", errors="replace")
        return p.returncode, p.stdout
    except subprocess.TimeoutExpired:
        return 124, "TIMEOUT"


def must(cmd, cwd=None, timeout=600):
    code, out = sh(cmd, cwd, timeout)
    if code != 0:
        raise RuntimeError(f"command failed: {' '.join(cmd)}\n{out[-2000:]}")
    return out


def prepare(task, folder, state):
    """before = old code + new tests. after = the real fix."""
    fix = task["fix_commit"]
    must(["git", "clone", "-q", "-c", "core.autocrlf=false", task["repo"], str(folder)])
    if state == "after":
        must(["git", "checkout", "-q", fix], folder)
    else:
        must(["git", "checkout", "-q", fix + "^"], folder)
        must(["git", "checkout", "-q", fix, "--", *task["test_files"]], folder)


def run_state(task, folder):
    """Install with network on, then run the tests RUNS times with network off."""
    name = "bugbot-" + uuid.uuid4().hex[:10]
    try:
        must(["docker", "create", "--name", name, "-w", "/work", task["image"],
              "sh", "-c", task["setup"]])
        must(["docker", "cp", f"{folder}/.", f"{name}:/work"])
        must(["docker", "start", "-a", name], timeout=SETUP_TIMEOUT)
        must(["docker", "commit", name, name])
        results = []
        for i in range(RUNS):
            run = f"{name}-{i}"
            results.append(sh(["docker", "run", "--name", run, "--network", "none",
                               "--memory", "4g", "--pids-limit", "512", "-w", "/work",
                               name, "sh", "-c", task["test"]], timeout=TEST_TIMEOUT))
            sh(["docker", "rm", "-f", run])
        return results
    finally:
        sh(["docker", "rm", "-f", name])
        sh(["docker", "rmi", "-f", name])


def judge(task, before, after):
    """Return a list of problems. An empty list means the bug is valid."""
    problems = []
    for i, (code, out) in enumerate(before, 1):
        if code == 0:
            problems.append(f"before run {i}: tests passed, so they do not catch the bug")
        elif task["expect_in_failure"] not in out:
            problems.append(f"before run {i}: failed for the wrong reason (exit {code})")
    for i, (code, _) in enumerate(after, 1):
        if code != 0:
            problems.append(f"after run {i}: tests still fail (exit {code})")
    return problems


def main(path):
    task = json.loads(Path(path).read_text(encoding="utf-8"))
    logs = Path("logs") / task["id"]
    logs.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="bugbot-"))
    results = {}
    try:
        for state in ("before", "after"):
            print(f"[{state}] cloning and testing...", flush=True)
            prepare(task, tmp / state, state)
            results[state] = run_state(task, tmp / state)
            for i, (code, out) in enumerate(results[state], 1):
                (logs / f"{state}-{i}.log").write_text(out, encoding="utf-8")
                print(f"  run {i}: exit {code}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    problems = judge(task, results["before"], results["after"])
    print("\n".join(problems) if problems else "VALID: fails before the fix, passes after.")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
