"""Offline evidence audit on the 34 validated dev tasks, using cached Git objects."""
import io
import json
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path, PurePosixPath

from bugbot.repository.context import select_evidence
from bugbot.repository.inspector import (
    ALLOWED_EXTENSIONS,
    IGNORED_DIRS,
    inspect_repository,
)

MODES = ((48000, 12000), (24000, 3000), (36000, 3000))

def git(cache, *args):
    return subprocess.check_output(["git", "-C", str(cache), *args], timeout=60)

def snapshot(cache, ref, root):
    with tarfile.open(fileobj=io.BytesIO(git(cache, "archive", ref))) as archive:
        for member in archive:
            path = PurePosixPath(member.name)
            if (not member.isfile() or path.is_absolute() or ".." in path.parts
                    or IGNORED_DIRS.intersection(path.parts)
                    or path.suffix.lower() not in ALLOWED_EXTENSIONS
                    or member.size > 2_000_000):
                continue
            target = root.joinpath(*path.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(archive.extractfile(member).read())

def score(cache, parent, fix, tests, excerpts):
    changes = git(cache, "diff", "--no-renames", "--unified=0", parent, fix).decode("utf-8", "replace")
    path = None
    relevant = {}
    for line in changes.splitlines():
        if line.startswith("--- "):
            path = line[6:] if line.startswith("--- a/") else None
            if path in tests or not path or Path(path).suffix not in {".py", ".js", ".ts", ".go", ".mjs", ".cjs", ".tsx", ".jsx"}:
                path = None
            if path:
                relevant.setdefault(path, [])
        elif path and line.startswith("-") and line[1:].strip():
            relevant[path].append(line[1:])
    visible = {path: set(value.splitlines()) for path, value in excerpts.items()}
    return {
        "all_source_files_visible": bool(relevant) and set(relevant) <= set(excerpts),
        "source_files": len(relevant),
        "changed_old_lines": sum(map(len, relevant.values())),
        "visible_old_lines_upper_bound": sum(
            line in visible.get(path, ())
            for path, lines in relevant.items() for line in lines
        ),
    }

def main(base):
    manifest = Path("benchmarks/manifest.json")
    entries = [e for e in json.loads(manifest.read_bytes())["tasks"]
               if e["status"] == "validated" and e["split"] == "dev"]
    for entry in entries:
        task = json.loads((manifest.parent / "tasks" / (entry["id"] + ".json")).read_bytes())
        cache = base / task["id"]
        fix = "FETCH_HEAD" if len(task["fix_commit"]) < 40 else task["fix_commit"]
        parent = fix + "^" if task["parent_commit"].endswith("^") else task["parent_commit"]
        tests = task.get("test_files", [])
        try:
            assert git(cache, "rev-parse", fix).decode().strip().startswith(task["fix_commit"])
            with tempfile.TemporaryDirectory(prefix="evidence-") as temp:
                root = Path(temp)
                snapshot(cache, parent, root)
                for test in tests:
                    path = PurePosixPath(test)
                    if path.is_absolute() or ".." in path.parts:
                        raise ValueError("Invalid test path")
                    target = root.joinpath(*path.parts)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(git(cache, "show", f"{fix}:{test}"))
                files = {item.path: (root / item.path).read_text(encoding="utf-8", errors="replace")
                         for item in inspect_repository(root)}
            description = "Investigate the failing tests in " + ", ".join(tests)
            for total, per_file in MODES:
                start = time.perf_counter()
                evidence = select_evidence(files, description, total, per_file)
                serialized = json.dumps(evidence)
                duration = time.perf_counter() - start
                print(json.dumps(dict(task=task["id"], total=total, per_file=per_file,
                                      evidence_chars=sum(map(len, evidence.values())),
                                      serialized_chars=len(serialized), seconds=duration,
                                      **score(cache, parent, fix, set(tests), evidence))), flush=True)
        except (OSError, subprocess.SubprocessError, ValueError, AssertionError) as exc:
            print(json.dumps(dict(task=task["id"], error=str(exc))), flush=True)

if __name__ == "__main__":
    main(Path(sys.argv[1]))
