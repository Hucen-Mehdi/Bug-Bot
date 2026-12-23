"""DEPRECATED DRAFT - kept for reference only.

This is a superseded pre-final version of agent.py. It is not maintained,
is not covered by the test suite, and must not be used for real runs.
Use agent.py or the modular package instead:  python -m bugbot --help

Running this file requires the explicit flag --i-know-this-is-a-draft.
"""

import argparse
import os
import requests
from dotenv import load_dotenv

load_dotenv()

API_KEY = os.getenv("NVIDIA_API_KEY")
BASE_URL = "https://integrate.api.nvidia.com/v1/chat/completions"


def ask_model(prompt, model=None):
    model = model or os.getenv("NVIDIA_MODEL")
    if not API_KEY:
        raise RuntimeError("NVIDIA_API_KEY missing from .env")

    response = requests.post(
        BASE_URL,
        headers={
            "Authorization": f"Bearer {API_KEY}",
            "Content-Type": "application/json",
        },
        json={
            "model": model,
            "messages": [
                {"role": "user", "content": prompt}
            ],
            "temperature": 0.2,
            "max_tokens": 3000,
        },
        timeout=120,
    )

    response.raise_for_status()
    return response.json()["choices"][0]["message"]["content"]




from pathlib import Path

IGNORED_DIRS = {
    ".git", ".venv", "venv", "__pycache__",
    "node_modules", ".next", "dist", "build"
}

IGNORED_FILES = {
    ".env", ".env.local"
}

def inspect_repository(repo_path, max_files=40):
    root = Path(repo_path).resolve()
    collected = []

    for path in root.rglob("*"):
        if not path.is_file():
            continue

        relative = path.relative_to(root)

        if any(part in IGNORED_DIRS for part in relative.parts):
            continue

        if path.name in IGNORED_FILES:
            continue

        if path.suffix not in {
            ".py", ".js", ".ts", ".tsx", ".jsx",
            ".rs", ".toml", ".json", ".md"
        }:
            continue

        try:
            content = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue

        collected.append(
            f"\n--- FILE: {relative} ---\n{content[:12000]}"
        )

        if len(collected) >= max_files:
            break

    return "\n".join(collected)

def analyze_bug(repo_path, bug_description, test_output, model):
    repository = inspect_repository(repo_path)

    prompt = f"""
You are an expert software debugging agent.

BUG DESCRIPTION:
{bug_description}

FAILING TEST OUTPUT:
{test_output}

REPOSITORY SOURCE:
{repository}

Your tasks:
1. Identify the root cause.
2. Identify the exact file and function responsible.
3. Propose the smallest safe fix.
4. Explain which tests should be run.

Do not invent files or functions.
Do not modify code yet.
Return your analysis clearly.
"""

    return ask_model(prompt, model=model)

import subprocess


def apply_patch(repo_path, patch_text):
    root = Path(repo_path).resolve()

    if not (root / ".git").exists():
        raise RuntimeError("Git repository required.")

    check = subprocess.run(
        ["git", "apply", "--check", "-"],
        cwd=root,
        input=patch_text,
        capture_output=True,
        text=True,
    )

    if check.returncode != 0:
        return {
            "success": False,
            "error": check.stderr,
        }

    result = subprocess.run(
        ["git", "apply", "-"],
        cwd=root,
        input=patch_text,
        capture_output=True,
        text=True,
    )

    return {
        "success": result.returncode == 0,
        "error": result.stderr,
    }

def get_git_diff(repo_path):
    result = subprocess.run(
        ["git", "diff", "--"],
        cwd=repo_path,
        capture_output=True,
        text=True,
    )

    if result.returncode != 0:
        raise RuntimeError(result.stderr)

    return result.stdout


def rollback_changes(repo_path):
    result = subprocess.run(
        ["git", "restore", "--worktree", "--", "."],
        cwd=repo_path,
        capture_output=True,
        text=True,
    )

    return result.returncode == 0

def run_tests_docker(repo_path, image, command, timeout=300):
    root = str(Path(repo_path).resolve())

    if not Path(root, ".git").exists():
        raise RuntimeError("Git repository required.")

    if not isinstance(command, list) or not command:
        raise ValueError("Command must be a non-empty list.")

    docker_command = [
        "docker", "run", "--rm",
        "--network", "none",
        "--memory", "2g",
        "--cpus", "2",
        "--pids-limit", "256",
        "--security-opt", "no-new-privileges",
        "--cap-drop", "ALL",
        "--read-only",
        "--tmpfs", "/tmp:rw,nosuid,size=512m",
        "-e", "HOME=/tmp",
        "-e", "PYTHONDONTWRITEBYTECODE=1",
        "-v", f"{root}:/workspace:rw",
        "-w", "/workspace",
        image,
        *command,
    ]

    try:
        result = subprocess.run(
            docker_command,
            capture_output=True,
            text=True,
            timeout=timeout,
        )

        return {
            "exit_code": result.returncode,
            "stdout": result.stdout[-12000:],
            "stderr": result.stderr[-12000:],
            "passed": result.returncode == 0,
        }

    except subprocess.TimeoutExpired:
        return {
            "exit_code": None,
            "stdout": "",
            "stderr": "Docker test timed out.",
            "passed": False,
        }

def generate_patch(repo_path, bug_description, test_output, model):
    repository = inspect_repository(repo_path)

    prompt = f"""
You are an expert software engineer fixing a real bug.

BUG:
{bug_description}

FAILING TEST OUTPUT:
{test_output}

SOURCE CODE:
{repository}

Return ONLY a valid unified Git diff.
Do not use Markdown code fences.
Do not explain anything.
Do not invent file paths.
Make the smallest safe change.
"""

    patch = ask_model(prompt, model=model).strip()

    if patch.startswith("```"):
        patch = patch.split("\n", 1)[1]
        patch = patch.rsplit("```", 1)[0].strip()

    if not patch.startswith("diff --git "):
        raise ValueError("Model did not return a valid Git diff.")

    return patch

def fix_bug(repo_path, bug_description, test_command, image, model):
    print("[1/5] Running baseline test...")

    before = run_tests_docker(
        repo_path, image, test_command
    )

    if before["passed"]:
        raise RuntimeError(
            "Baseline test passed. No reproducible bug found."
        )

    print("[2/5] Analyzing bug and generating patch...")

    test_output = before["stdout"] + before["stderr"]

    patch = generate_patch(
        repo_path,
        bug_description,
        test_output,
        model,
    )

    print("[3/5] Applying patch...")

    applied = apply_patch(repo_path, patch)

    if not applied["success"]:
        raise RuntimeError(f"Patch rejected: {applied['error']}")

    print("[4/5] Running tests after fix...")

    after = run_tests_docker(
        repo_path, image, test_command
    )

    if not after["passed"]:
        print("[5/5] Fix failed. Rolling back...")
        rollback_changes(repo_path)
        return {
            "success": False,
            "reason": "Tests failed after patch.",
            "before": before,
            "after": after,
        }

    print("[5/5] Fix verified!")

    return {
        "success": True,
        "patch": patch,
        "before": before,
        "after": after,
        "diff": get_git_diff(repo_path),
    }
def main():
    parser = argparse.ArgumentParser(description="Bug-Bot autonomous fixer")

    parser.add_argument("--repo", required=True)
    parser.add_argument("--bug", required=True)
    parser.add_argument("--test", required=True)
    parser.add_argument("--image", required=True)

    args = parser.parse_args()

    model = os.getenv("NVIDIA_MODEL")

    if not model:
        raise RuntimeError("NVIDIA_MODEL missing from .env")

    result = fix_bug(
        repo_path=args.repo,
        bug_description=args.bug,
        test_command=args.test,
        image=args.image,
        model=model,
    )

    print("\n===== RESULT =====")
    print("Success:", result["success"])
    print("Reason:", result.get("reason", "Fix verified"))
    if result["success"]:
        print("\nPatch:\n", result["patch"])
        print("\nGit diff:\n", result["diff"])


if __name__ == "__main__":
    import sys as _sys
    if "--i-know-this-is-a-draft" not in _sys.argv:
        print("agent_pre_final.py is a deprecated draft; use agent.py or python -m bugbot. Pass --i-know-this-is-a-draft to run it anyway.", file=_sys.stderr)
        raise SystemExit(2)
    _sys.argv.remove("--i-know-this-is-a-draft")
    main()