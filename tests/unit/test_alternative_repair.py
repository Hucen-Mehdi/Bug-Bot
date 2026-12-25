import json
import subprocess

import pytest

from bugbot.core import orchestrator
from bugbot.core.config import Settings
from bugbot.execution.test_runner import TestResult
from bugbot.models.gateway import ModelGateway, ModelResponse
from bugbot.patches.edit import EditFormatError
from bugbot.patches.generator import RejectedPatch, _validate_alternative

DIAGNOSIS = {
    "root_cause": "the subtraction operator computes a difference",
    "affected_files": ["calc.py"],
    "explanation": "the current result is incorrect",
    "proposed_fix": "change arithmetic behavior",
}
WRONG = {"path": "calc.py", "old": "    return a - b", "new": "    return a * b"}
RIGHT = {"path": "calc.py", "old": "    return a - b", "new": "    return a + b"}
TRACE = 'Traceback (most recent call last):\n  File "/workspace/test_calc.py", line 7\nAssertionError: 6 != 5'
HYPOTHESIS = {
    "cause": "The trial multiplication produces six so it cannot satisfy the required sum.",
    "traceback_quote": "AssertionError: 6 != 5",
    "source_path": "calc.py",
    "source_quote": "return a - b",
}


@pytest.mark.parametrize("distinct", [True, False])
def test_duplicate_triggers_evidence_based_strategy_with_bounded_calls(tmp_path, monkeypatch, distinct):
    repo = tmp_path / "checkout"
    repo.mkdir()
    source = repo / "calc.py"
    source.write_bytes(b"def add(a, b):\n    return a - b\n")
    (repo / "test_calc.py").write_bytes(b"from calc import add\nassert add(2, 3) == 5\n")
    for args in (("init", "-q"), ("add", "."), ("-c", "user.name=Fixture", "-c",
                 "user.email=fixture@example.invalid", "commit", "-qm", "fixture")):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, timeout=15)
    monkeypatch.setattr(orchestrator, "clone_repository", lambda *a, **k: repo)
    baseline = TestResult(("test",), 1, "AssertionError: -1 != 5", "", 0.1, False)
    monkeypatch.setattr(orchestrator.Reproducer, "reproduce", lambda *a, **k: (baseline, True))
    tested = []

    def verify(image, command, repository):
        body = source.read_text()
        tested.append(body)
        return TestResult(tuple(command), int("a + b" not in body), TRACE, "", 0.1, False)

    monkeypatch.setattr(orchestrator, "run_in_sandbox", verify)
    prompts = []

    class ScriptedProvider:
        def complete(self, prompt):
            prompts.append(prompt)
            index = len(prompts)
            if index == 1:
                data = DIAGNOSIS
            elif index in (2, 3):
                assert "rejected patch diff" not in prompt
                assert "Return only one valid JSON object" in prompt
                candidate = WRONG if index == 2 else {
                    "path": "calc.py", "old": "def add(a, b):\n    return a - b",
                    "new": "def add(a, b):\n    return a * b",
                }
                data = {"edits": [candidate]}
            elif index == 4:
                assert "rejected patch diff" in prompt
                assert "+    return a * b" in prompt
                assert TRACE in prompt
                assert '"calc.py": "def add(a, b):\\n    return a - b\\n"' in prompt
                assert "distinct" in prompt and "traceback_quote" in prompt
                assert "FILE: relative/path" not in prompt
                data = {"hypothesis": HYPOTHESIS, "edits": [RIGHT if distinct else WRONG]}
            else:
                pytest.fail("Model exceeded one planner call and three fixer calls.")
            return ModelResponse(json.dumps(data), "fake", 10, 10, 20, "stop")

    settings = Settings(
        provider="fake", model="fake", api_key="", base_url="https://example.invalid",
        max_attempts=3, max_cost_usd=2, request_timeout_s=10,
        workspace_root=tmp_path / "state", log_level="INFO",
    )
    runner = orchestrator.Orchestrator(settings)
    runner.gateway = ModelGateway(ScriptedProvider(), retries=0)
    kwargs = {"expected_failure": "AssertionError"}
    if distinct:
        result = runner.run("https://github.com/example/fixture", "wrong sum", ["test"], "fake", **kwargs)
        assert result["attempts"] == 3
        assert "a + b" in source.read_text()
    else:
        with pytest.raises(orchestrator.RepeatedEditError):
            runner.run("https://github.com/example/fixture", "wrong sum", ["test"], "fake", **kwargs)
        assert "a - b" in source.read_text()
    assert len(prompts) == 4
    assert len(tested) == (2 if distinct else 1)
    assert sum("a * b" in patch for patch in tested) == 1


@pytest.mark.parametrize(("key", "value", "code"), [
    ("cause", DIAGNOSIS["root_cause"], "repeated_hypothesis"),
    ("traceback_quote", "An invented traceback line", "ungrounded_hypothesis"),
    ("source_quote", "return a * b", "ungrounded_hypothesis"),
])
def test_alternative_must_cite_actual_failure_and_current_source(key, value, code):
    hypothesis = dict(HYPOTHESIS, **{key: value})
    rejected = RejectedPatch("+    return a * b", TRACE, DIAGNOSIS["root_cause"])
    with pytest.raises(EditFormatError) as caught:
        _validate_alternative(json.dumps({"hypothesis": hypothesis, "edits": [RIGHT]}),
                              rejected, {"calc.py": "    return a - b\n"})
    assert caught.value.code == code
