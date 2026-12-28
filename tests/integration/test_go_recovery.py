"""Exercise Go checksum recovery without external modules or network access."""
import json
import zipfile
from uuid import uuid4

from bugbot.execution.sandbox import prepare_image, remove_prepared_image, run_in_sandbox
from bugbot.repository.scan import _plan, _test_failures


def test_missing_checksums_survive_image_commit(tmp_path, monkeypatch):
    monkeypatch.setenv("BUGBOT_OFFLINE_SETUP", "1")
    dep = "example.org/lib"
    proxy = tmp_path / "proxy" / dep / "@v"
    proxy.mkdir(parents=True)
    mod = f"module {dep}\n\ngo 1.13\n"
    (proxy / "v1.0.0.mod").write_bytes(mod.encode())
    (proxy / "v1.0.0.info").write_text(json.dumps(
        {"Version": "v1.0.0", "Time": "2020-01-01T00:00:00Z"}))
    with zipfile.ZipFile(proxy / "v1.0.0.zip", "w") as z:
        z.writestr(dep + "@v1.0.0/go.mod", mod)
        z.writestr(dep + "@v1.0.0/lib.go", "package lib\nconst N = 7\n")
    manifest = b"module example.org/app\n\ngo 1.13\n\nrequire example.org/lib v1.0.0\n"
    (tmp_path / "go.mod").write_bytes(manifest)
    (tmp_path / "testdata").mkdir()
    (tmp_path / "testdata/main.go").write_bytes(
        b'package main\nimport _ "example.org/lib"\nfunc main() {}\n')
    (tmp_path / "app_test.go").write_bytes(
        b'package app\nimport ("testing"; "os"; "os/exec"; "example.org/lib")\n'
        b'func TestDependency(t *testing.T) { if lib.N != 7 { t.Fatal(lib.N) } }\n'
        b'func TestArtifact(t *testing.T) { if err := os.WriteFile("artifact", nil, 0600); err != nil { t.Fatal(err) } }\n'
        b'func TestNested(t *testing.T) { out, err := exec.Command("go", "run", '
        b'"testdata/main.go").CombinedOutput(); if err != nil { t.Fatal(err, string(out)) } }\n')
    prepare, command = _plan(tmp_path, "go")
    tag = "bb-checksum-" + uuid4().hex
    try:
        prepare_image("golang:1.22", "export GOPROXY=file:///workspace/proxy GOSUMDB=off; "
                      + prepare, tag, repository=tmp_path)
        result = run_in_sandbox(tag, command, tmp_path, timeout=90, executable_tmp=True)
        assert _test_failures("go", result)[0] == "tests_passed", result.stderr
        assert "TestDependency" in result.stdout
        assert not (tmp_path / "artifact").exists()
        assert not (tmp_path / "go.sum").exists()
        assert (tmp_path / "go.mod").read_bytes() == manifest
    finally:
        remove_prepared_image(tag)
