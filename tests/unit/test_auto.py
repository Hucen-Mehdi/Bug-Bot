import pytest
from unittest.mock import patch
from bugbot.core.auto import auto_repair, candidate_diff, suite_cases
from bugbot.core.errors import BugBotError


@pytest.mark.parametrize("path", ["test_sample.py","tests/core.py","src/math.test.js","go.mod","math_test.go"])
def test_reject_test_or_config_edits(path):
    with pytest.raises(BugBotError):
        candidate_diff({path:b"original"}, {path:b"tampered"},
                       "go" if path.endswith("go") else "javascript" if path.endswith(".js") else "python")


def test_green_scan_never_calls_model(tmp_path, monkeypatch):
    monkeypatch.setenv("BUGBOT_WORKSPACE_ROOT",str(tmp_path))
    with patch("bugbot.core.auto.clone_repository",return_value=tmp_path), \
         patch("bugbot.core.auto.loop.must",return_value="abc"), \
         patch("bugbot.core.auto.scan_checkout",return_value=[dict(status="tests_passed")]), \
         patch("openmo_stream.send") as api:
        result=auto_repair("https://github.com/example/project")
        assert result["status"]=="no_reproduced_failure" and result["model_requests"]==0
        api.assert_not_called()


def test_reject_external_url():
    with pytest.raises(BugBotError):
        auto_repair("https://elsewhere.invalid/example/test")


def test_skip_cannot_replace_original_pass():
    assert suite_cases("javascript",0,"ok 1 - test # SKIP ignored\n# tests 1\n")==([],[])
