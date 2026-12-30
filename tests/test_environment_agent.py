import json
import os
import socket
import zipfile
from types import SimpleNamespace

import pytest

from bugbot import production
from bugbot.core.errors import BugBotError
from bugbot.execution import build_proxy, environment_agent as agent, python_env


def bash(cmd):
    fence = chr(96)*3
    return fence+"bash\n"+cmd+"\n"+fence


@pytest.mark.parametrize("ip", ["127.0.0.1", "169.254.169.254", "172.17.0.1", "10.0.0.1", "192.168.0.1"])
def test_private_dns_rejected(ip, monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_: [(0, 0, 0, "", (ip, 443))])
    with pytest.raises(ValueError):
        build_proxy.destination(b"CONNECT pypi.org:443 HTTP/1.1")


def test_proxy_allowlist(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_: [(0, 0, 0, "", ("1.1.1.1", 443))])
    assert build_proxy.destination(b"CONNECT pypi.org:443 HTTP/1.1") == ("1.1.1.1", 443)
    for host in ("host.docker.internal:443", "pypi.org:80", "example.com:443"):
        with pytest.raises(ValueError):
            build_proxy.destination(f"CONNECT {host} HTTP/1.1".encode())


@pytest.mark.parametrize("cap, spent, expected", [(.20, 10, 40000010), (.02, 100, 20000000)])
def test_subcap_restored_on_failure(tmp_path, monkeypatch, cap, spent, expected):
    run = production.Run(tmp_path, cap, lambda *_: pytest.fail())
    run.cfg = {}
    run.money.spent = spent
    monkeypatch.setattr(agent, "Builder", lambda *_: SimpleNamespace(image=None, discard=lambda: None))

    def session(*_):
        assert run.money.cap == expected
        run.money.spent += 10
        raise BugBotError("stop")
    monkeypatch.setattr(run, "session", session)
    with pytest.raises(BugBotError, match="stop"):
        agent.recover(run, tmp_path, None, "failed")
    assert run.money.cap == int(cap*1e9) and run.money.spent == spent+10


@pytest.mark.skipif(not os.getenv("BB_DOCKER_TEST"), reason="local Docker images required")
def test_offline_recovery(tmp_path, monkeypatch):
    monkeypatch.setenv("BUGBOT_OFFLINE_SETUP", "1")
    monkeypatch.setenv("TEST_SECRET", "not-for-build")
    repo = tmp_path/"repo"
    repo.mkdir()
    (repo/"calc.py").write_text("import missing_lib\nvalue = missing_lib.value\n")
    (repo/"test_calc.py").write_text("import unittest, calc\nclass T(unittest.TestCase):\n"
                                    "    def test_value(self): self.assertEqual(calc.value, 7)\n")
    (repo/".env").write_text("private")
    dist = "missing_lib-1.0.dist-info/"
    with zipfile.ZipFile(repo/"missing_lib-1.0-py3-none-any.whl", "w") as wheel:
        wheel.writestr("missing_lib.py", "value = 7")
        wheel.writestr(dist+"METADATA", "Metadata-Version: 2.1\nName: missing-lib\nVersion: 1.0\n")
        wheel.writestr(dist+"WHEEL", "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
        wheel.writestr(dist+"RECORD", "missing_lib.py,,\n")
    commands = [
        "bad format", bash("bb_python 3.12"),
        bash('test ! -f .env && test ! -S /var/run/docker.sock && test -z "$TEST_SECRET"\n'
             'test ! -w /usr && mkdir -p "$PYTHONPATH" && echo ok >/opt/env/marker'),
        bash("bb_verify"), bash("echo wrong >/opt/env/marker; exit 1"),
        bash("echo changed > test_calc.py"),
        bash('grep ok /opt/env/marker; python -m pip install --no-index ./*.whl'), bash("bb_verify")]
    replies = iter(commands)

    def fake(payload, timeout):
        return dict(usage=dict(prompt_tokens=100, completion_tokens=30, total_tokens=130),
                    choices=[dict(message=dict(content=next(replies)), finish_reason="stop")])

    run = production.Run(tmp_path, .2, fake)
    run.cfg = dict(python_env.plan(repo), runner="unittest", targets=["discover"], modules=["calc"])
    try:
        rc, cases, _ = agent.recover(run, repo, None, "missing_lib")
        assert rc == 0 and list(cases.values()) == ["PASSED"]
        assert run.calls == len(commands) and 0 < run.money.spent <= agent.LIMIT
        journal = [json.loads(line) for line in (tmp_path/"environment-journal.jsonl").read_text().splitlines()]
        assert [entry["status"] for entry in journal] == [
            "failed", "malformed", "reset", "snapshot", "gate_failed",
            "rollback", "rollback", "snapshot", "verified"]
        assert "Changed input" in journal[6]["detail"]
        assert len(json.loads((tmp_path/"environment-recipe.json").read_text())["commands"]) == 2
    finally:
        if run.image != production.UNPACKAGED_IMAGE:
            agent.remove_prepared_image(run.image)



@pytest.mark.parametrize("fails", [False, True])
def test_only_after_deterministic_failure(tmp_path, monkeypatch, fails):
    run = production.Run(tmp_path, .10, lambda *_: pytest.fail())
    repo = tmp_path/"repo"
    repo.mkdir()
    (repo/"calc.py").write_text("x=1")
    calls = []

    def verify(*_):
        if fails:
            raise BugBotError("imports")
        return 0, {"a": "PASSED"}, ""

    def recover(*args):
        calls.append(str(args[-1]))
        return 0, {"a": "PASSED"}, ""

    monkeypatch.setattr(python_env, "verify", verify)
    monkeypatch.setattr(agent, "recover", recover)
    def stop(*_):
        raise BugBotError("at reproducer")
    monkeypatch.setattr(run, "eligible", lambda: iter([(1, 23, "fake issue")]))
    monkeypatch.setattr(run, "reproduce", stop)
    with pytest.raises(BugBotError, match="at reproducer"):
        run.repair(repo, "org/calc")
    assert calls == (["imports"] if fails else [])


@pytest.mark.skipif(not os.getenv("BB_DOCKER_TEST"), reason="local Docker images required")
def test_private_proxy_no_external_request(tmp_path, monkeypatch):
    import contextlib
    import time
    monkeypatch.delenv("BUGBOT_OFFLINE_SETUP", raising=False)
    with contextlib.ExitStack() as stack:
        builder = agent.Builder(tmp_path, {}, None, stack, time.monotonic()+60)
        stack.callback(builder.discard)
        builder.select("3.13")
        output = builder.step("""python - <<'PY'
import os,socket,sys,urllib.parse
assert sys.version_info[:2] == (3,13)
assert not any(row.split()[1]=='00000000' for row in open('/proc/net/route'))
proxy=urllib.parse.urlparse(os.environ['https_proxy'])
with socket.create_connection((proxy.hostname,proxy.port),5) as sock:
    sock.sendall(b'CONNECT host.docker.internal:443 HTTP/1.1\\r\\n\\r\\n')
    print(sock.recv(100))
PY""")
        assert "403 Forbidden" in output
