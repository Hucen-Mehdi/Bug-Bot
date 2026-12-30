from types import SimpleNamespace

import pytest

from bugbot.execution import python_env as env
from bugbot.repository import manager


def test_full_pinned_checkout(tmp_path, monkeypatch):
    calls = []
    def fake(cmd, **kwargs):
        calls.append(cmd)
        if "clone" in cmd:
            dest = tmp_path/"demo"
            dest.mkdir()
            (dest/".gitmodules").touch()
        return SimpleNamespace(stdout=b"abcdef1234")
    monkeypatch.setattr(manager.subprocess, "run", fake)
    manager.clone_repository("https://github.com/org/demo", tmp_path,
                             parent_commit="abcdef1234", full=True)
    assert "--tags" in calls[0] and "--depth" not in calls[0]
    assert "checkout" in calls[-2]
    assert calls[-1][-4:] == ["submodule", "update", "--init", "--recursive"]


def test_ci_tox_plan_and_install(tmp_path, monkeypatch):
    ci = tmp_path/".github/workflows"
    ci.mkdir(parents=True)
    (ci/"tests.yml").write_text("run: pip install -e .[testing]\n- name: Run pytest\nrun: pytest tests\n")
    (tmp_path/"tox.ini").write_text("[testenv]\ncommands=pytest other\ndeps=\n pytest-xdist\n")
    (tmp_path/"tests").mkdir()
    (tmp_path/"pyproject.toml").write_text('[project]\nname="demo"\n')
    (tmp_path/"demo.py").touch()
    cfg = env.plan(tmp_path)
    assert cfg["targets"] == ["tests"] and cfg["modules"] == ["demo"]
    assert cfg["extras"]["testing"] == ".github/workflows/tests.yml"
    assert cfg["deps"]["pytest-xdist"] == "tox.ini"
    monkeypatch.setattr(env, "prepare_image", lambda image, cmd, tag, **kw: cmd)
    cmd = env.install(tmp_path, cfg)
    assert "-e '.[testing]'" in cmd and "pytest-xdist" in cmd


def test_unittest_through_make(tmp_path):
    ci = tmp_path/".github/workflows"
    ci.mkdir(parents=True)
    (ci/"ci.yml").write_text("run: make test\n")
    (tmp_path/"Makefile").write_text("test:\n\tpython -m unittest test\n")
    cfg = env.plan(tmp_path)
    assert cfg["runner"] == "unittest" and cfg["targets"] == ["test"]


def test_nox_without_executing_code(tmp_path):
    (tmp_path/"req.txt").touch()
    (tmp_path/"noxfile.py").write_text(
        'raise AssertionError\ndef tests(session):\n session.install("-r","req.txt")\n session.run("pytest")\n')
    assert env.plan(tmp_path)["requirements"] == {"req.txt": "noxfile.py"}


def test_scm_generated_file(tmp_path):
    p = tmp_path/"pyproject.toml"
    p.write_text('[tool.setuptools_scm]\nwrite_to="src/lib/version.py"\n')
    cfg = env.plan(tmp_path, "v1.2.3")
    assert cfg["generated"] == "src/lib/version.py"
    assert "scm_version" not in cfg
    p.write_text('[tool.setuptools_scm]\nwrite_to="../../outside.py"\n')
    assert not env.plan(tmp_path)["generated"]


@pytest.mark.parametrize("rc,cases,out,expected", [
    (0, {"a": "PASSED"}, "", "imports"),
    (5, {}, "BB_IMPORTS_OK", "collection"),
    (1, {"a": "PASSED"}, "BB_IMPORTS_OK", "execution"),
    (0, {"b": "PASSED"}, "BB_IMPORTS_OK", "repeatability"),
    (0, {"a": "PASSED"}, "BB_IMPORTS_OK", "ready"),
])
def test_gate(rc, cases, out, expected):
    assert env.gate((0, {"a": "PASSED"}, "BB_IMPORTS_OK"), (rc, cases, out)) == expected


def test_all_red_is_not_a_useful_baseline():
    red = (1, {"a": "FAILED"}, "BB_IMPORTS_OK")
    assert env.gate(red, red) == "insufficient passes"


def test_git_modes_restored_only_in_copy():
    assert env.restore_modes({}) == ""
    cmd = env.restore_modes({"executables": ["tools/run checks"]})
    assert "chmod 644" in cmd and "chmod 755 -- './tools/run checks'" in cmd
    with pytest.raises(env.BugBotError):
        env.restore_modes({"executables": ["../outside"]})
