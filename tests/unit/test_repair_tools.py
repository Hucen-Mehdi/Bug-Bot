import json
import time

import pytest

from bugbot.agents.repair_tools import RepairTools, decode, visible
from bugbot.core.config import Settings
from bugbot.core.errors import BugBotError, ModelError, PatchError
from bugbot.core.orchestrator import Orchestrator
from bugbot.execution.test_runner import TestResult


def edit(text, name="module.py", **kwargs):
    return dict(tool="edit", reason="exercise the observed failure",
                edits=[dict(path=name, start=1, end=1, text=text)], **kwargs)


def read(name="module.py"):
    return {"tool": "read", "path": name}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "module.py").write_bytes(b"answer = 0\r\n")
    (root / "checks.py").write_text("assert answer == 2\n")
    fake = tmp_path / "calls"
    settings = Settings("fake", "fake", "", "https://example.org", 3, 5, 20,
                        tmp_path, "INFO", fake_response_file=str(fake), tool_repair=True)
    monkeypatch.setattr("bugbot.core.orchestrator.clone_repository", lambda *a, **kw: root)
    def invoke(calls, verify, failure="FAILED exact regression"):
        fake.write_text("\n---BUGBOT---\n".join(
            c if isinstance(c, str) else json.dumps(c) for c in calls))
        monkeypatch.setattr("bugbot.agents.agents.run_in_sandbox",
                            lambda *a: TestResult((), 1, failure, "", 0, False))
        monkeypatch.setattr("bugbot.core.orchestrator.run_in_sandbox", verify)
        runner = Orchestrator(settings)
        assert runner.gateway.retries == 0 and runner.gateway.budget.max_cost_usd == 2
        return runner.run("https://github.com/example/app", "wrong result", "original",
                          "local", expected_failure="FAILED", test_files=["checks.py"])
    return root, settings, invoke


def test_tool_loop_recovers_and_verifies(setup):
    root, _, invoke = setup
    tested = []
    def verify(image, command, repo, timeout):
        assert command == ["sh", "-c", "original"] and 0 < timeout <= 300
        tested.append((repo / "module.py").read_bytes())
        return TestResult((), int(len(tested) == 1), "failure signal", "", 0, False)
    record = invoke(["__EMPTY__", "{", {"tool":"search", "query":"answer"}, read(),
                     edit("answer = ("), edit("answer = 1"), edit("answer = 1"),
                     edit("answer = 2", test=False), {"tool":"test"}], verify)
    assert record["status"] == "completed"
    assert tested == [b"answer = 1\r\n", b"answer = 2\r\n"]
    assert record["tools"][6]["rejected"]
    assert record["tools"][-1]["passed"]
    assert (root / "checks.py").read_text() == "assert answer == 2\n"


def test_rejects_infrastructure_failure(setup):
    with pytest.raises(BugBotError, match="inconclusive"):
        setup[2]([], None, "docker unavailable")


def test_stops_on_timeout_and_restores(setup):
    root, _, invoke = setup
    def timeout(*args, **kwargs):
        return TestResult((), 124, "", "", 1, True)
    with pytest.raises(BugBotError, match="timed out"):
        invoke([read(), edit("answer = 1")], timeout)
    assert (root / "module.py").read_bytes() == b"answer = 0\r\n"


def test_provider_unavailable_no_retry(setup):
    with pytest.raises(ModelError, match="timed out"):
        setup[2](["__TIMEOUT__", read(), edit("answer = 1")], None)


def test_invalid_calls_bounded(setup):
    with pytest.raises(BugBotError, match="call limit"):
        setup[2]([{"tool":"shell","cmd":"exit"}], None)


def test_safety_and_ranges(setup):
    root, cfg, _ = setup
    files = {p.name:p.read_text() for p in root.iterdir()}
    tools = RepairTools(root, files, ["checks.py"], "", "", files, cfg, [], time.monotonic()+5)
    assert "module.py:1" in tools.search({"query":"answer"})
    assert not visible(root, "credentials.py")
    with pytest.raises(PatchError, match="Read"):
        tools.stage(edit("x = 1"))
    with pytest.raises(PatchError, match="Closest"):
        tools.read(read("../module.py"))
    tools.read(read("checks.py"))
    with pytest.raises(PatchError, match="read-only"):
        tools.stage(edit("x = 1", "checks.py"))
    tools.read(read())
    proposal = edit("x = 1")
    proposal["edits"] *= 2
    with pytest.raises(PatchError, match="Overlapping"):
        tools.stage(proposal)
    tools.deadline = 0
    with pytest.raises(BugBotError, match="time limit"):
        tools.propose(None)


@pytest.mark.parametrize("raw", ["[]", "null", '{"tool":[]}', '[] trailing', None])
def test_bad_call(raw):
    with pytest.raises(PatchError):
        decode(raw)


def test_no_identical_read_loop(setup):
    with pytest.raises(BugBotError, match="Repeated identical"):
        setup[2]([read()], None)


def test_budget_refuses_before_provider_call():
    from bugbot.models.gateway import ModelGateway
    from bugbot.models.budget import Budget
    gateway = ModelGateway(None, retries=0, budget=Budget(0.00001, "unknown", 1))
    with pytest.raises(ModelError, match="Budget exceeded"):
        gateway.complete("hello", timeout_s=10)
    assert gateway.requests == 0


def test_bad_proposals_do_not_spin(setup):
    bad = edit("answer = (")
    different_reason = dict(bad, reason="reworded explanation")
    with pytest.raises(BugBotError, match="Repeated duplicate"):
        setup[2]([read(), bad, different_reason, read(), bad], None)


def test_restore_missing_single_line_indent(setup):
    root, cfg, _ = setup
    original = "def f():\n    return 0\n"
    tools = RepairTools(root, {"module.py": original}, [], "", "", [], cfg, [], time.monotonic()+5)
    tools.read(read())
    change = edit("return 1")
    change["edits"][0].update(start=2, end=2)
    tools.stage(change)
    assert tools.pending[0]["module.py"] == "def f():\n    return 1\n"


def test_helium_never_falls_back_in_tool_mode(setup, monkeypatch):
    from dataclasses import replace
    from bugbot.models.providers.gemini import GeminiProvider
    provider = GeminiProvider(replace(setup[1], provider="gemini", model="gemini-helium"))
    def quota(*args):
        raise ModelError("HTTP 429")
    monkeypatch.setattr(provider, "_native_complete", quota)
    monkeypatch.setattr(provider, "_nvidia_fallback", lambda: pytest.fail("Unexpected fallback"))
    with pytest.raises(ModelError, match="429"):
        provider.complete("test")


def test_helium_medium_thinking(setup, monkeypatch):
    from dataclasses import replace
    from unittest.mock import Mock
    from bugbot.models.providers.gemini import GeminiProvider
    provider = GeminiProvider(replace(setup[1], provider="gemini", model="gemini-helium"))
    monkeypatch.setenv("GEMINI_THINKING_LEVEL", "medium")
    monkeypatch.setenv("GEMINI_THINKING_BUDGET", "0")
    post = Mock()
    post.return_value.json.return_value = {
        "candidates": [{"content": {"parts": [{"text": "test"}]}}],
        "usageMetadata": {"candidatesTokenCount": 10, "thoughtsTokenCount": 20}}
    monkeypatch.setattr(provider._session, "post", post)
    assert provider.complete("test").completion_tokens == 30
    config = post.call_args.kwargs["json"]["generationConfig"]
    assert config["thinkingConfig"] == {"thinkingLevel": "MEDIUM"}


def test_tagged_read_and_edit(setup):
    raw = ("Inspecting.<tool_call>read<arg_key>path</arg_key><arg_value>module.py</arg_value>"
           "<arg_key>start</arg_key><arg_value>1</arg_value></tool_call>")
    assert decode(raw) == dict(read(), start=1)
    proposal = edit("answer = 2")
    tagged = ("<tool_call>edit<arg_key>reason</arg_key><arg_value>correct result</arg_value>"
              "<arg_key>edits</arg_key><arg_value>" + json.dumps(proposal["edits"])
              + "</arg_value></tool_call>")
    record = setup[2]([raw, tagged], lambda *a, **kw: TestResult((), 0, "", "", 0, False))
    assert record["status"] == "completed"


def test_batch_read_then_edit(setup):
    raw = ('Checking.\n{"tool":"search","query":"answer"}\n'
           '{"tool":"read","path":"module.py","start":1,"end":1"}')
    record = setup[2]([raw, edit("answer = 2")], lambda *a, **kw: TestResult((), 0, "", "", 0, False))
    assert record["tools"][0]["tools"] == ["search", "read"]
    assert record["status"] == "completed"


@pytest.mark.parametrize("bad", [
    '{"tool":"read"}{"tool":"edit"}', '{"tool":"test"}{"tool":"read"}',
    '{"tool":"read"}' * 5, '{"tool":"edit","end":1"}',
    '{"tool":"read","tool":"edit"}', '{"tool":"read"} trailing',
    '<tool_call>read<arg_key>path</arg_key></tool_call>',
    '<tool_call>read', '{"tool":"read"}{"tool":',
])
def test_reject_ambiguous_batches(bad):
    from bugbot.agents.tool_calls import decode_calls
    with pytest.raises(PatchError):
        decode_calls(bad)


def test_bounded_repair_keeps_original_and_test(setup):
    from unittest.mock import Mock
    from bugbot.agents.repair_tools import REPAIR_ONLY
    from bugbot.models.providers.local import _repair_options

    root, cfg, _ = setup
    files = {"module.py": "answer = 0\n", "checks.py": "def test_x():\n    assert answer == 2"}
    tools = RepairTools(root, files, ["checks.py"], "wrong answer", "failed",
                        [], cfg, [], time.monotonic()+10)
    tools.history.append(tools.read(read()))
    tools.bound_investigation(["checks.py::test_x"])
    gateway = Mock()
    gateway.complete.side_effect = [Mock(content=json.dumps(c)) for c in [
        read(), {"tool": "search", "query": "answer"},
        {k: v for k, v in edit("answer = 2", test=True).items() if k != "tool"}]]
    paths, _ = tools.propose(gateway)
    assert paths == ["module.py"]
    prompts = [c.args[0] for c in gateway.complete.call_args_list]
    assert [p.startswith(REPAIR_ONLY) for p in prompts] == [False, False, True]
    assert "assert answer == 2" in prompts[-1] and "1|answer = 0" in prompts[-1]
    assert len(prompts[-1]) <= tools.limit
    schema = _repair_options(prompts[-1])[1]["response_format"]["json_schema"]["schema"]
    assert schema["properties"]["tool"]["const"] == "edit"


def test_no_unbounded_reads_after_transition(setup):
    from unittest.mock import Mock
    root, cfg, _ = setup
    tools = RepairTools(root, {"module.py": "answer = 0"}, [], "", "", [], cfg,
                        [], time.monotonic()+10)
    tools.bound_investigation([])
    gateway = Mock()
    gateway.complete.side_effect = [Mock(content=json.dumps(c)) for c in [
        read(), {"tool": "search", "query": "answer"}, read(), read()]]
    with pytest.raises(BugBotError, match="No repair"):
        tools.propose(gateway)
    assert gateway.complete.call_count == 4
    assert (root / "module.py").read_bytes() == b"answer = 0\r\n"


def test_only_infer_unambiguous_edit_in_repair_phase():
    from bugbot.agents.tool_calls import decode_calls
    args = edit("answer = 2", test=True)
    del args["tool"]
    with pytest.raises(PatchError):
        decode_calls(json.dumps(args))
    for patch in ({"test": False}, {"other": True}, {"reason": ""}, {"edits": []}):
        with pytest.raises(PatchError):
            decode_calls(json.dumps({**args, **patch}), edit_only=True)


def test_correction_replays_noop_and_failed_test(setup):
    from unittest.mock import Mock
    root, cfg, _ = setup
    tools = RepairTools(root, {"module.py": "answer = 0\n"}, [], "wrong result", "",
                        [], cfg, [], time.monotonic()+15)
    tools.bound_investigation([])
    gateway = Mock()
    gateway.complete.side_effect = [Mock(content=json.dumps(c)) for c in (
        read(), {"tool": "search", "query": "answer"}, edit("answer = 0"), edit("answer = 1"))]
    tools.propose(gateway)
    prompt = gateway.complete.call_args.args[0]
    assert "No change" in prompt and "1|answer = 0" in prompt
    tools.failed_test("FAILED test.py::test_regression - AssertionError: expected two")
    correction = tools.prompt()
    assert "test_regression" in correction and "answer = 1" in correction
    assert "1|answer = 0" in correction and len(correction) <= tools.limit
    assert (root / "module.py").read_bytes() == b"answer = 0\r\n"


def test_single_external_test_flag_only_in_repair():
    from bugbot.agents.tool_calls import decode_calls
    raw = json.dumps(edit("answer = 2")) + ', "test": true}'
    assert decode_calls(raw, edit_only=True) == [edit("answer = 2", test=True)]
    with pytest.raises(PatchError):
        decode_calls(raw)
    for bad in (raw.replace("true", "false"), raw + '{"tool":"test"}'):
        with pytest.raises(PatchError):
            decode_calls(bad, edit_only=True)


def test_header_only_edit_does_not_drop_a_suite():
    from bugbot.agents.repair_tools import _python_header_end
    code = "if enabled:\n    run()\nelse:\n    stop()\n"
    assert _python_header_end(code, 1, 2, "if ready:  # condition") == 1
    assert _python_header_end(code, 1, 2, "if ready: run()") == 2
    assert _python_header_end(code, 1, 3, "if ready:") == 3
    assert _python_header_end(code, 1, 2, "if ):") == 2


def test_repair_feedback_includes_newly_broken_test(setup):
    root, cfg, _ = setup
    files = {"module.py": "answer = 0", "checks.py": "def test_other():\n    assert valid()"}
    tools = RepairTools(root, files, ["checks.py"], "", "", [], cfg, [], time.monotonic()+10)
    tools.edit_only = True
    tools.last_edit = edit("answer = 1")
    tools.correction_evidence("FAILED checks.py::test_other - AssertionError")
    assert "assert valid()" in tools.correction
    assert "1|answer = 0" in tools.correction
    assert "answer = 1" in tools.correction


def test_inherited_regression_uses_traceback_and_preserves_original_test(setup):
    root, cfg, _ = setup
    files = {
        "module.py": "class Engine:\n    def first(self): return 0\n    def second(self): return 1",
        "tests/test_child.py": "def test_initial():\n    assert initial()",
        "tests/base.py": "class Base:\n    def test_other(self):\n        assert other()",
    }
    tools = RepairTools(root, files, [], "", "", [], cfg, [{}, {}], time.monotonic()+10)
    tools.bound_investigation(["tests/test_child.py::Child::test_initial"])
    tools.edit_only = True
    tools.last_edit = edit("class Updated:")
    tools.correction_evidence("tests/base.py:3: AssertionError\nFAILED tests/test_child.py::Child::test_other")
    prompt = tools.prompt()
    assert "assert initial()" in prompt and "assert other()" in prompt
    assert "tests/base.py test_other" in prompt and "3|    def second" in prompt
    assert len(prompt) <= tools.limit
    assert not tools._test_window("missing.py::test_other", "tests/base.py:1: error")
    assert not tools._test_window("missing.py::test_other", "../outside.py:3: error")


def test_stable_failure_keeps_assertions_and_discards_run_metadata():
    from bugbot.agents.repair_tools import stable_failure
    first = "<function fn at 0x123456789abc>\nassert 0x12345678\n=== 1 failed, 2 passed in 3.50s ==="
    other = first.replace("0x123456789abc", "0x987654321abc").replace("3.50s", "21.52s")
    assert stable_failure(first) == stable_failure(other)
    assert "assert 0x12345678" in stable_failure(first)


def test_stable_repair_keeps_both_attempts_and_new_lead(setup):
    root, cfg, _ = setup
    tools = RepairTools(root, {"module.py": "answer = 0"}, [], "failure", "", [], cfg,
                        [{}, {}], time.monotonic()+10)
    tools.stable_repair = True
    tools.bound_investigation([])
    for number in (1, 2):
        tools.last_edit = edit(f"answer = {number}")
        tools.failed_test(f"FAILED checks.py::test_{number} - AssertionError")
    tools.next_lead = "fresh source window"
    prompt = tools.prompt()
    for part in ("fresh source window", "answer = 1", "answer = 2", "test_1", "test_2"):
        assert part in prompt
    assert len(prompt) <= tools.limit


def test_no_repeated_identical_repair_request(setup):
    from unittest.mock import Mock
    root, cfg, _ = setup
    tools = RepairTools(root, {"module.py": "answer = 0"}, [], "failure", "", [], cfg,
                        [{}, {}], time.monotonic()+10)
    tools.stable_repair = True
    tools.bound_investigation([])
    tools.initial_evidence = "numbered source"
    gateway = Mock()
    gateway.complete.return_value.content = "{"
    with pytest.raises(BugBotError, match="No new evidence"):
        tools.propose(gateway)
    assert gateway.complete.call_count == 2
