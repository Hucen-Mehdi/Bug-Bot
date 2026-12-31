"""Infer Python test environments without executing repository workflows on the host."""
import ast
import configparser
import json
import re
import shlex
import subprocess
import time
from pathlib import Path
from uuid import uuid4

try:
    import tomllib
except ImportError:
    import tomli as tomllib

from bugbot.core.errors import BugBotError
from bugbot.execution.sandbox import prepare_image, run_in_sandbox

BASE = "bugbot-python-git:3.12"
WORK = "/tmp/bugbot-project"


def metadata(repo):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args], timeout=30).decode().strip()
    entries = git("ls-files", "--stage", "--recurse-submodules", "-z").split("\0")
    executable = [e.split("\t", 1)[1] for e in entries if e.startswith("100755 ")]
    return {"executables": executable, "commit": git("rev-parse", "HEAD"), "description": git("describe", "--tags", "--always"),
            "shallow": git("rev-parse", "--is-shallow-repository"),
            "submodules": git("submodule", "status", "--recursive")}


def registry_constraints(text):
    """Pin only unambiguous registry versions. Never use URLs from a lockfile."""
    if not text:
        return []
    lock = tomllib.loads(text)
    if lock.get("version") != 1:
        return []
    versions = {}
    for item in lock.get("package", []):
        name = re.sub(r"[-_.]+", "-", item.get("name", "").lower())
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", name):
            continue
        version = item.get("version", "") if "registry" in item.get("source", {}) else ""
        versions.setdefault(name, set()).add(version)
    return [f"{name}=={v}" for name, values in sorted(versions.items()) if len(values) == 1
            for v in values if re.fullmatch(r"[0-9][a-zA-Z0-9.+!_-]*", v)]


def plan(repo, description=""):
    def read(name):
        path = repo/name
        return path.read_text(encoding="utf8", errors="replace") if path.is_file() else ""

    manifest = tomllib.loads(read("pyproject.toml"))
    project = manifest.get("project", {})
    deps, extras, requirements, env = {"pytest": "runner"}, {}, {}, {}
    command = None
    runner = "pytest"
    targets = []
    origin = "default pytest discovery"
    choices = []
    workflows = sorted((repo/".github/workflows").glob("*.y*ml"),
                       key=lambda p: (not bool(re.match("test|ci|integration", p.stem)), p.name))

    def add_req(name, source):
        if (re.fullmatch(r"[\w./-]+\.txt", name) and not Path(name).is_absolute()
                and ".." not in Path(name).parts and not name.startswith("-") and (repo/name).is_file()):
            requirements.setdefault(name, source)

    def add_extra(name, source):
        if re.fullmatch(r"[\w-]+", name):
            extras.setdefault(name, source)

    def add_dep(dep, source):
        if re.fullmatch(r"[\w][\w.-]*(?:\[[\w,-]+\])?[<>=!~.,* \w-]*", dep):
            deps.setdefault(dep, source)

    for path in workflows:
        source = path.relative_to(repo).as_posix()
        if re.search(r"lint|release|publish", path.name, re.I):
            continue
        text = read(source)
        for line in text.splitlines():
            if re.match(r"^\s*(?:-\s*)?(?:name:|#)", line):
                continue
            if "pip install" in line:
                for req in re.findall(r"-r\s+([\w./-]+\.txt)", line):
                    add_req(req, source)
                for group in re.findall(r"\.\[([\w,-]+)\]", line):
                    for extra in group.split(","):
                        if re.match("test|dev", extra):
                            add_extra(extra, source)
                for pkg in re.findall(r"\bpytest(?:-[\w-]+)?\b", line):
                    add_dep(pkg, source)
            if command or "--codspeed" in line or re.search(r"\bbench(?:marks?)?/", line):
                continue
            if re.search(r"\bmake test\s*$", line):
                rule = re.search(r"(?m)^test:.*\n((?:\t.*\n?)+)", read("Makefile"))
                if rule:
                    line = rule[1].strip()
                    source += " -> Makefile:test"
            if re.search(r"(?:^|\s)(?:pytest|unittest)(?:\s|$)", line) and "install" not in line:
                command, origin = line.strip(), source
            elif re.search(r"\b(?:tox|nox)\s+-", line):
                choices.append(source+" -> "+("tox" if "tox" in line else "nox"))

    tox = configparser.ConfigParser(interpolation=None, strict=False)
    tox.read_string(read("tox.ini"))
    section = tox["testenv"] if "testenv" in tox else {}
    for dep in section.get("deps", "").splitlines():
        dep = dep.strip()
        if dep.startswith("-r"):
            add_req(dep[2:].strip(), "tox.ini")
        else:
            add_dep(dep, "tox.ini")
    for extra in section.get("extras", "").split():
        add_extra(extra, "tox.ini")
    for line in section.get("setenv", "").splitlines():
        key, _, value = line.strip().partition("=")
        if key in {"DJANGO_SETTINGS_MODULE", "PYTHONWARNINGS", "TZ"} and re.fullmatch(r"[\w.]+", value):
            env[key] = value
    if not command:
        for line in section.get("commands", "").splitlines():
            if re.search(r"\b(pytest|unittest)\b", line) and not line.strip().startswith("#"):
                command, origin = line.strip(), "tox.ini [testenv]"
                break
    if not command and read("noxfile.py"):
        for fn in ast.parse(read("noxfile.py")).body:
            if not isinstance(fn, ast.FunctionDef) or fn.name not in {"test", "tests"}:
                continue
            for call in ast.walk(fn):
                if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute):
                    continue
                args = [a.value for a in call.args if isinstance(a, ast.Constant) and isinstance(a.value, str)]
                if call.func.attr == "install":
                    if args[:1] == ["-r"] and len(args) > 1:
                        add_req(args[1], "noxfile.py")
                    else:
                        for dep in args:
                            add_dep(dep, "noxfile.py")
                if call.func.attr == "run" and args[:1] == ["pytest"]:
                    command, origin = " ".join(args), "noxfile.py:"+fn.name

    for group in section.get("dependency_groups", "").split():
        for dep in manifest.get("dependency-groups", {}).get(group, []):
            if isinstance(dep, str):
                add_dep(dep, "tox.ini -> pyproject.toml dependency-groups."+group)
    if not extras and not requirements:
        for key in ("test", "tests", "testing", "dev"):
            if key in project.get("optional-dependencies", {}):
                add_extra(key, "pyproject.toml")
                break
            if key in manifest.get("dependency-groups", {}):
                for dep in manifest["dependency-groups"][key]:
                    if isinstance(dep, str):
                        add_dep(dep, "pyproject.toml dependency-groups."+key)
                break
        if not extras and len(deps) == 1 and not command:
            for name in ("requirements-test.txt", "requirements-testing.txt", "tests/requirements.txt",
                         "requirements-dev.txt", "requirements.txt"):
                add_req(name, "manifest")
                if requirements:
                    break

    # Read test recipes as data only. Never execute a project's task runner here.
    for filename in ("Justfile", "justfile", "Makefile"):
        if any(re.search(r"\bpytest\b", line) and "--all-extras" in line.split()
               for line in read(filename).splitlines() if not line.lstrip().startswith("#")):
            for extra in project.get("optional-dependencies", {}):
                add_extra(extra, filename+" pytest --all-extras")
            break

    if command:
        runner = "unittest" if "unittest" in command else "pytest"
        args = shlex.split(command.split(runner, 1)[1])
        skip_value = False
        for index, arg in enumerate(args):
            if skip_value:
                skip_value = False
                continue
            if arg == "--cov" and index+1 < len(args) and re.fullmatch(r"[\w.-]+", args[index+1]) and not args[index+1].startswith("-"):
                targets.append("--cov="+args[index+1])
                skip_value = True
                continue
            if runner == "unittest" and re.fullmatch(r"discover|-p|[\w.*]+", arg):
                targets.append(arg)
            elif runner == "pytest" and re.fullmatch(r"[\w./-]+", arg) and not arg.startswith(("-", "/")):
                if ".." not in Path(arg).parts and (repo/arg).exists():
                    targets.append(arg)
            elif re.fullmatch(r"--cov(?:-fail-under)?=[\w.]+|--cov(?:-append)?|--cov-branch", arg):
                targets.append(arg)
    src = repo/"src" if (repo/"src").is_dir() else repo
    modules = [p.name for p in sorted(src.iterdir()) if p.name.isidentifier()
               and (p/"__init__.py").is_file() and p.name not in {"tests", "test", "docs", "examples", "scripts"}]
    name = project.get("name", "").replace("-", "_")
    if not name:
        found = re.search(r"""\bname\s*=\s*['"]([\w.-]+)""", read("setup.py"))
        name = found[1].replace("-", "_") if found else ""
    if name and (name in modules or (src/(name+".py")).is_file()):
        modules = [name]
    if not modules:
        modules = [p.stem for p in sorted(src.glob("*.py")) if p.stem.isidentifier()
                   and p.stem not in {"setup", "conftest", "noxfile"} and not p.stem.startswith("test")]
    # pytest-cov may be required by a selected command or by pytest addopts.
    option_sources = [(origin, command or "")]
    for filename in ("pytest.ini", "setup.cfg", "tox.ini", "pyproject.toml"):
        option_sources.append((filename, read(filename)))
    for filename, options in option_sources:
        if re.search(r"(?<![\w-])--cov(?:\b|=)", options):
            add_dep("pytest-cov", filename)
            break
    scm = manifest.get("tool", {}).get("setuptools_scm", {})
    hatch = manifest.get("tool", {}).get("hatch", {})
    vcs = hatch.get("build", {}).get("hooks", {}).get("vcs", {})
    generated = scm.get("write_to") or scm.get("version_file") or vcs.get("version-file") or ""
    if (not re.fullmatch(r"[\w./-]+\.py", generated) or generated.startswith(("/", "-"))
            or ".." in Path(generated).parts or (repo/generated).exists()):
        generated = ""
    packaged = any((repo/f).is_file() for f in ("pyproject.toml", "setup.py", "setup.cfg"))
    # Only accept a pure-Python build flag explicitly used in CI and setup.py.
    build_env = {}
    setup = read("setup.py")
    if re.search(r"\bExtension\(", setup):
        for path in workflows:
            source = path.relative_to(repo).as_posix()
            for flag in re.findall(r"\b(DISABLE_[A-Z_]+)=1\s+python\S*\s+setup.py\s+bdist_wheel", read(source)):
                if re.search(r"""os\.environ\.get\(['"]"""+flag+r"""['"]\)\s*==\s*['"]1['"]""", setup):
                    build_env[flag] = source
    return dict(uv_constraints=registry_constraints(read("uv.lock")), deps=deps, extras=extras, requirements=requirements, env=env, runner=runner,
                origin=origin, selected=command, targets=targets, modules=modules, choices=choices,
                build_env=build_env, generated=generated, packaged=packaged, base=BASE)


def default_config():
    """Starting point when the project files cannot be planned."""
    return dict(uv_constraints=[], deps={"pytest": "runner"}, extras={}, requirements={}, env={},
                runner="pytest", origin="default", selected=None, targets=[], modules=[], choices=[],
                build_env={}, generated="", packaged=True, base=BASE)


def remaining(deadline, maximum):
    if deadline is None:
        return maximum
    seconds = int(deadline-time.monotonic())
    if seconds <= 0:
        raise BugBotError("Environment deadline")
    return min(seconds, maximum)


def ensure_base(deadline=None):
    if subprocess.run(["docker", "image", "inspect", BASE], capture_output=True, timeout=remaining(deadline, 15)).returncode:
        recipe = Path(__file__).with_name("python-git.Dockerfile").read_bytes()
        subprocess.run(["docker", "build", "-t", BASE, "-"], input=recipe, check=True, timeout=remaining(deadline, 600))


def install(repo, cfg, *, history=None, log=None):
    if not cfg["packaged"]:
        raise BugBotError("No installable Python project")
    project = "." + ("["+",".join(cfg["extras"])+"]" if cfg["extras"] else "")
    args = ["python", "-m", "pip", "install", "--disable-pip-version-check", "--no-cache-dir",
            "-e", project, *cfg["deps"]]
    for req in cfg["requirements"]:
        args.extend(["-r", req])
    cmd = f"set -e; cp -R /workspace {WORK}; cd {WORK}; "
    if history is not None:
        ensure_base(cfg.get("gate_deadline"))
        cmd += restore_modes(cfg)+"git read-tree HEAD; git describe --tags --always; "
    pins = cfg.get("uv_constraints")
    if pins:
        # Pass only constraints, so unrelated dev packages are never installed.
        args.extend(["--constraint", "/tmp/bb-constraints.txt"])
    args.extend(["--retries", "0"])
    cmd += shlex.join(["env", "PIP_DEFAULT_TIMEOUT=90", "PIP_RETRIES=0", *[key+"=1" for key in cfg["build_env"]], *args])
    if cfg["generated"]:
        cmd += "; mkdir /opt/generated; cp --parents "+shlex.quote(cfg["generated"])+" /opt/generated/"
    if history is not None:
        cmd += "; rm -rf -- .git"
    return prepare_image(BASE, cmd, "bb-python-"+uuid4().hex, repository=repo,
                         timeout=remaining(cfg.get("gate_deadline"), 1200),
                         history=history, install_log=log, constraints=pins)



# Executed only in a network-disabled container. Emit test identities even
# when pytest plugins change progress formatting or unittest uses stderr.
IMPORTS = r"""
import importlib, json, pathlib, sys
root = pathlib.Path.cwd()
modules = json.loads(sys.argv[1])
if not modules:
    raise RuntimeError("No import target")
for name in modules:
    path = pathlib.Path(importlib.import_module(name).__file__).resolve()
    print("BB_IMPORT", name, path, flush=True)
    if root not in path.parents:
        raise RuntimeError("Import outside workspace")
print("BB_IMPORTS_OK", flush=True)
"""

DRIVER = r"""
import json, sys
mode, args = json.loads(sys.argv[1])
sys.argv = [mode, *args]
cases = {}
if mode == "unittest":
    import unittest
    class Result(unittest.TextTestResult):
        def startTest(self, test):
            cases[test.id()] = "FAILED"
            super().startTest(test)
        def addSuccess(self, test):
            cases[test.id()] = "PASSED"
            super().addSuccess(test)
        def addError(self, test, err):
            cases[test.id()] = "ERROR"
            super().addError(test, err)
        def addSkip(self, test, reason):
            cases[test.id()] = "SKIPPED"
            super().addSkip(test, reason)
        def addExpectedFailure(self, test, err):
            cases[test.id()] = "XFAIL"
            super().addExpectedFailure(test, err)
    suite = unittest.main(module=None, exit=False,
        testRunner=unittest.TextTestRunner(verbosity=2, resultclass=Result)).result
    rc = int(not suite.wasSuccessful())
else:
    import pytest
    class Results:
        failure = None
        @pytest.hookimpl(tryfirst=True)
        def pytest_runtest_makereport(self, item, call):
            if call.when == "call" and call.excinfo and item.nodeid == "test_bugbot_issue.py::test_regression":
                exc = call.excinfo.value
                frame = exc.__traceback__
                if frame:
                    while frame.tb_next:
                        frame = frame.tb_next
                    code = frame.tb_frame.f_code
                    self.failure = [type(exc).__name__, code.co_name, code.co_filename]

        def pytest_runtest_logreport(self, report):
            key = report.nodeid
            if report.failed:
                cases[key] = "FAILED" if report.when == "call" else "ERROR"
            elif report.skipped:
                cases.setdefault(key, "XFAIL" if hasattr(report, "wasxfail") else "SKIPPED")
            elif report.when == "call":
                cases[key] = "XPASS" if hasattr(report, "wasxfail") else "PASSED"
    results = Results()
    rc = pytest.main(args, plugins=[results])
    if results.failure:
        print("\nBB_EXCEPTION "+json.dumps(results.failure), flush=True)
print("\nBB_RESULTS "+json.dumps(cases), flush=True)
sys.exit(rc)
"""


def restore_modes(cfg):
    # Windows bind mounts can mark every file executable. Restore Git modes
    # only in the throwaway writable copy.
    if "executables" not in cfg:
        return ""
    cmd = "find . -type f -exec chmod 644 {} +; "
    for name in cfg["executables"]:
        if not name or name.startswith("/") or ".." in name.split("/"):
            raise BugBotError("Invalid tracked path")
        path = shlex.quote("./"+name)
        cmd += f"if test -f {path}; then chmod 755 -- {path}; fi; "
    return cmd


def execute(repo, image, cfg, probe=None):
    mode = "pytest" if probe else cfg["runner"]
    args = ["-o", "addopts=", probe] if probe else list(cfg["targets"])
    if mode == "pytest":
        args += ["--color=no", "-vv", "-p", "no:cacheprovider", "--tb=short"]

    run = f"set -e; cp -R /workspace {WORK}; cd {WORK}; "
    if cfg["generated"]:
        if cfg.get("prefix"):
            generated = shlex.quote(cfg["generated"])
            run += f"cp -- /opt/env/generated/{generated} {generated}; "
        else:
            run += "cp -R /opt/generated/. ./; "
    run += restore_modes(cfg)
    run += 'export PYTHONPATH="$PWD:$PWD/src"; '
    if cfg.get("prefix"):
        run += 'export PYTHONPATH="$PYTHONPATH":'+shlex.quote(cfg["prefix"])+"; "
    prefix = ["env", "PYTEST_XDIST_AUTO_NUM_WORKERS=2", *[f"{k}={v}" for k, v in cfg["env"].items()], "python", "-c"]
    # Keep imports out of the test process so coverage instruments module startup.
    run += shlex.join([*prefix, IMPORTS, json.dumps(cfg["modules"])]) + "; "
    run += shlex.join([*prefix, DRIVER, json.dumps([mode, args])])
    timeout = remaining(cfg.get("gate_deadline"), 360 if probe else 720)
    result = run_in_sandbox(image, ["sh", "-c", run], repo, timeout=timeout)
    out = result.stdout+"\n"+result.stderr
    records = re.findall(r"^BB_RESULTS (.+)$", result.stdout, re.M)
    cases = json.loads(records[0]) if len(records) == 1 else {}
    return result.return_code, cases, re.sub(r"^BB_RESULTS .+$", "", out, flags=re.M)


def failures(cases):
    return {k: v for k, v in cases.items() if v in {"FAILED", "ERROR"}}


def consistent_exit(rc, cases):
    return rc in (0, 1) and bool(rc) == bool(failures(cases))


def gate(first, second):
    for rc, cases, out in (first, second):
        if rc == 124:
            return "timeout"
        if "BB_IMPORTS_OK" not in out.splitlines():
            return "imports"
        if not cases:
            return "collection"
        if not consistent_exit(rc, cases):
            return "execution"
        # Require a strict majority of the executed tests, excluding skips.
        if list(cases.values()).count("PASSED") <= len(failures(cases)):
            return "insufficient passes"
    if first[:2] != second[:2]:
        return "repeatability"
    return "ready"


def verify(repo, image, cfg, folder):
    runs = []
    for name in ("baseline", "repeat"):
        result = execute(repo, image, cfg)
        (folder/(name+".log")).write_bytes(result[2].encode())
        (folder/(name+".json")).write_text(json.dumps(result[1], sort_keys=True))
        runs.append(result)
    stage = gate(*runs)
    (folder/"gate.json").write_text(json.dumps(dict(stage=stage, codes=[r[0] for r in runs],
        counts=[len(r[1]) for r in runs], passed=list(runs[0][1].values()).count("PASSED"),
        failed=list(runs[0][1].values()).count("FAILED"),
        pre_existing=failures(runs[0][1]))))
    if stage != "ready":
        raise BugBotError("Environment gate failed: "+stage)
    return runs[0]
