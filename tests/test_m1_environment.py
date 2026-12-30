"""Model-free checks for production environment recovery."""
import json
import subprocess
from types import SimpleNamespace

import pytest

from bugbot import production
from bugbot.execution import python_env as env
from bugbot.execution import sandbox


def test_history_has_tags_but_no_host_config_or_file_blobs(tmp_path):
    src = tmp_path/"src"
    dest = tmp_path/"build"
    src.mkdir()
    dest.mkdir()

    def git(repo, *args):
        return subprocess.check_output(["git", "-C", str(repo), *args]).strip()

    git(src, "init", "-q")
    git(src, "config", "user.name", "Local fixture")
    git(src, "config", "user.email", "local@example.org")
    git(src, "remote", "add", "origin", "https://dummy:secret@example.org/project")
    git(src, "config", "custom.value", "do-not-copy")
    (src/"a").write_bytes(b"private fixture")
    git(src, "add", "a")
    git(src, "commit", "-qm", "base")
    git(src, "tag", "-a", "v1.0", "-m", "release")
    git(src, "commit", "--allow-empty", "-qm", "second")
    (src/".git/hooks/post-checkout").write_text("do-not-copy")
    sandbox.export_history(src, dest)
    assert git(dest, "describe", "--tags") == git(src, "describe", "--tags")
    assert git(dest, "rev-parse", "HEAD") == git(src, "rev-parse", "HEAD")
    assert not git(dest, "remote")
    assert not (dest/".git/config").exists() and not (dest/".git/hooks").exists()
    assert b"blob" not in git(dest, "cat-file", "--batch-all-objects", "--batch-check")
    assert ".git" in sandbox._ignored_entries(str(src), [".git"])


def test_hatch_metadata(tmp_path):
    (tmp_path/"pyproject.toml").write_text(
        '[build-system]\nrequires=["hatch-vcs"]\n[tool.hatch]\nversion.source="vcs"\n'
        'build.hooks.vcs.version-file="src/lib/version.py"\n')
    cfg = env.plan(tmp_path, "v1.0-43-gtag")
    assert cfg["generated"] == "src/lib/version.py"
    assert "scm_version" not in cfg


def test_tox_plugin_and_test_group(tmp_path):
    (tmp_path/"tests").mkdir()
    (tmp_path/"lib").mkdir()
    (tmp_path/"tox.ini").write_text(
        "[testenv]\nextras=web\ndependency_groups=tests\ncommands=pytest tests --cov lib\n")
    (tmp_path/"pyproject.toml").write_text('[dependency-groups]\ntests=["pytest-asyncio"]\n')
    cfg = env.plan(tmp_path)
    assert cfg["targets"] == ["tests", "--cov=lib"]
    assert {"pytest-cov", "pytest-asyncio"}.issubset(cfg["deps"])


def test_stable_partial_suite_is_recorded(tmp_path, monkeypatch):
    cases = {"a": "PASSED", "b": "PASSED", "c": "PASSED", "x": "ERROR", "y": "FAILED"}
    run = (1, cases, "BB_IMPORTS_OK")
    monkeypatch.setattr(env, "execute", lambda *_: run)
    env.verify(tmp_path, "fake", {}, tmp_path)
    assert json.loads((tmp_path/"gate.json").read_text())["pre_existing"] == {"x": "ERROR", "y": "FAILED"}
    assert env.gate(run, (1, dict(cases, x="FAILED"), run[2])) == "repeatability"
    assert env.gate(run, (1, cases, "")) == "imports"


@pytest.mark.parametrize("changes,accepted", [
    ({}, True), ({"old": "PASSED"}, True), ({"old": "SKIPPED"}, False),
    ({"old": "FAILED"}, False), ({"new": "ERROR"}, False), ({"a": "SKIPPED"}, False),
])
def test_regression_gate(tmp_path, monkeypatch, changes, accepted):
    run = production.Run(tmp_path, .15, lambda *_: pytest.fail())
    run.pre_existing = {"old": "ERROR"}
    cases = dict({"old": "ERROR", "a": "PASSED", "b": "PASSED"}, **changes)
    def test(work, name, probe=False):
        if probe:
            return 0, {production.TEST+"::test_regression": "PASSED"}, ""
        return int(bool(env.failures(cases))), cases, "suite"
    monkeypatch.setattr(run, "test", test)
    assert not run.verify_candidate(tmp_path, "", {"a", "b"}, "fake")[0]
    assert bool(run.verify_candidate(tmp_path, "probe", {"a", "b"}, "fake")[0]) == accepted
    run.pre_existing[production.TEST+"::test_regression"] = "FAILED"
    assert not run.verify_candidate(tmp_path, "probe", {"a", "b"}, "fake")[0]


@pytest.mark.parametrize("error,success,attempts", [
    (b"ReadTimeoutError", True, 2), (b"connection reset", False, 2),
    (b"invalid requirement", False, 1),
])
def test_install_logging_and_retry(tmp_path, monkeypatch, error, success, attempts):
    calls = []
    def fake(cmd, **kwargs):
        if cmd[1] != "run":
            return SimpleNamespace(returncode=0)
        calls.append(cmd)
        ok = success and len(calls) > 1
        return SimpleNamespace(returncode=0 if ok else 1, stdout=b"start"+b"x"*1200,
                               stderr=b"installed" if ok else error)
    monkeypatch.setattr(sandbox.subprocess, "run", fake)
    log = tmp_path/"install.log"
    if success:
        assert sandbox.prepare_image("base", "pip", "tag", install_log=log) == "tag"
    else:
        with pytest.raises(sandbox.SandboxError):
            sandbox.prepare_image("base", "pip", "tag", install_log=log)
    assert len(calls) == attempts
    assert log.read_bytes().count(b"start"+b"x"*1200) == attempts
    assert error in log.read_bytes()


def test_pytest_all_extras_preserves_test_group_and_skips_benchmark(tmp_path):
    workflows = tmp_path/".github"/"workflows"
    workflows.mkdir(parents=True)
    (workflows/"ci.yml").write_text("run: pytest --codspeed bench/\n")
    (tmp_path/"Justfile").write_text("test:\n    uv run --all-extras --group test pytest tests\n")
    (tmp_path/"pyproject.toml").write_text(
        '[project.optional-dependencies]\nformats=["yaml"]\nfast=["native"]\n'
        '[dependency-groups]\ntest=["hypothesis"]\n')
    cfg = env.plan(tmp_path)
    assert set(cfg["extras"]) == {"formats", "fast"}
    assert "hypothesis" in cfg["deps"]
    assert "bench/" not in cfg["targets"]


def test_timeout_is_not_collection_or_proof(tmp_path, monkeypatch):
    limits = []

    def timeout(image, command, repo, timeout):
        limits.append(timeout)
        return SimpleNamespace(return_code=124, stdout="BB_IMPORTS_OK\n[100%]", stderr="")

    monkeypatch.setattr(env, "run_in_sandbox", timeout)
    cfg = env.plan(tmp_path)
    suite = env.execute(tmp_path, "fake", cfg)
    target = env.execute(tmp_path, "fake", cfg, "test_probe.py")
    assert limits == [720, 360]
    assert env.gate(suite, target) == "timeout"
    assert not env.consistent_exit(124, {"a": "PASSED"})


def test_build_isolation_inherits_bounded_pip_settings(tmp_path, monkeypatch):
    (tmp_path/"pyproject.toml").write_text('[project]\nname="demo"\n')
    monkeypatch.setattr(env, "prepare_image", lambda base, command, tag, **kw: command)
    command = env.install(tmp_path, env.plan(tmp_path))
    assert "PIP_DEFAULT_TIMEOUT=90" in command
    assert "PIP_RETRIES=0" in command


def test_uv_lock_constrains_without_installing_unrelated_packages(tmp_path, monkeypatch):
    (tmp_path/"pyproject.toml").write_text('[project]\nname="demo"\n')
    (tmp_path/"uv.lock").write_text('version=1\n' + "".join(
        f'[[package]]\nname="{name}"\nversion="{version}"\nsource={{{kind}="ignored"}}\n'
        for name, version, kind in [
            ("util", "1.3", "registry"), ("only_dev", "2", "registry"),
            ("ambig", "1", "registry"), ("ambig", "2", "registry"),
            ("demo", "1", "editable"), ("other", "1", "git"),
            ("bad", "1 --index-url", "registry")]))
    cfg = env.plan(tmp_path)
    monkeypatch.setattr(env, "prepare_image", lambda base, cmd, tag, **kw: (cmd, kw))
    cmd, kwargs = env.install(tmp_path, cfg)
    assert kwargs["constraints"] == ["only-dev==2", "util==1.3"]
    assert "--constraint /tmp/bb-constraints.txt" in cmd
    assert "only-dev" not in cmd and "ignored" not in cmd
