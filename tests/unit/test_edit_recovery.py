import json
from unittest.mock import Mock

import pytest

from bugbot.models.gateway import ModelResponse
from bugbot.patches.edit import (
    EditFormatError,
    EditTargetError,
    apply_edits,
    parse_edits,
)
from bugbot.patches.generator import generate_edits
from bugbot.repository.context import select_retry_evidence


@pytest.mark.parametrize(("tail", "code", "expected"), [
    ("FILE: app.py", "incomplete_block", "<<<<<<< SEARCH"),
    ("FILE: app.py\n<<<<<<< SEARCH\nold", "incomplete_block", "======="),
    ("FILE: app.py\n<<<<<<< SEARCH\nold\n=======\nnew", "incomplete_block", ">>>>>>> REPLACE"),
    ("FILE: app.py\n<<<<<<< SEARCH\n=======\nnew\n>>>>>>> REPLACE", "empty_search", "non-empty"),
])
def test_rejects_whole_reply_with_exact_block_diagnostic(tail, code, expected):
    complete = "FILE: one.py\n<<<<<<< SEARCH\nbefore\n=======\nafter\n>>>>>>> REPLACE"
    with pytest.raises(EditFormatError) as caught:
        parse_edits(complete + "\n" + tail)
    error = caught.value
    assert (error.code, error.block, error.path) == (code, 2, "app.py")
    assert expected in str(error)
    assert "reply line" in str(error)


def test_accepts_fenced_crlf_blocks_with_empty_replacement():
    reply = "Here is the edit.\r\n" + chr(96) * 3 + "\r\n"
    reply += "FILE: a.py\r\n<<<<<<< SEARCH\r\n    delete_me()\r\n=======\r\n>>>>>>> REPLACE\r\n"
    reply += chr(96) * 3
    assert parse_edits(reply) == [{"path": "a.py", "old": "    delete_me()", "new": ""}]


def test_json_retry_rejects_conflicting_aliases_and_never_prints_raw_payload():
    with pytest.raises(EditFormatError, match="Conflicting values for path"):
        parse_edits('{"edits":[{"path":"app.py","file":"other.py","old":"x","new":"y"}]}')
    with pytest.raises(EditFormatError, match="repeats a key"):
        parse_edits('{"path":"app.py","old":"x","new":"y","new":"z"}')
    with pytest.raises(EditFormatError) as caught:
        parse_edits('{"edits":[{"path":"app.py","old":"RAW_PAYLOAD_SECRET","new":')
    assert caught.value.code == "invalid_json"
    assert "RAW_PAYLOAD_SECRET" not in str(caught.value)


def test_reply_cannot_mix_formats_after_complete_block():
    reply = "FILE: one.py\n<<<<<<< SEARCH\nbefore\n=======\nafter\n>>>>>>> REPLACE"
    with pytest.raises(EditFormatError, match="single format"):
        parse_edits(reply + "\n" + '{"path":"two.py","old":"x","new":"y"}')


def test_retry_prompt_contains_current_source_precise_feedback_and_failing_test():
    files = {f"noise/decoy{i}.py": "unrelated_name = 3\n" * 200 for i in range(30)}
    files.update({
        "src/calc.py": "def calculate(value):\n    return value - 1\n",
        "tests/test_calc.py": "def test_calculate_edge():\n    assert calculate(3) == 4\n",
    })
    test_output = "FAILED tests/test_calc.py::test_calculate_edge - AssertionError"
    selected = select_retry_evidence(
        files, "calc regression", 1200, failure_output=test_output,
        attempted_paths=("src/calc.py", "../secrets.env"),
    )
    assert list(selected)[:2] == ["src/calc.py", "tests/test_calc.py"]
    assert sum(map(len, selected.values())) <= 1200
    assert "../secrets.env" not in selected
    gateway = Mock()
    reply = json.dumps({"edits": [{"path": "src/calc.py", "old": "return value - 1", "new": "return value + 1"}]})
    gateway.complete.return_value = ModelResponse(reply, "fake", 10, 4, 14, "stop")
    generate_edits(
        gateway, "regression", "calculation", selected,
        feedback=test_output + "\nEdit 2: Incomplete edit. Missing >>>>>>> REPLACE.",
        edit_format="json",
    )
    prompt, = gateway.complete.call_args.args
    assert "Return only one valid JSON object" in prompt
    assert "Missing >>>>>>> REPLACE" in prompt
    assert "return value - 1" in prompt
    assert "test_calculate_edge" in prompt
    assert "Do not edit tests" in prompt


def test_missing_source_path_lists_candidate_without_applying(tmp_path):
    repo = tmp_path
    (repo / "src").mkdir()
    source = repo / "src" / "calc.py"
    source.write_bytes(b"value = 1\n")
    with pytest.raises(EditTargetError) as caught:
        apply_edits(repo, [{"path": "calc.py", "old": "1", "new": "2"}],
                    source_paths={"src/calc.py"})
    assert caught.value.candidates == ("src/calc.py",)
    assert source.read_bytes() == b"value = 1\n"


def test_identical_duplicate_json_keys_do_not_change_edit_meaning():
    reply = '{"path":"app.py","old":"value = 1","new":"value = 2","new":"value = 2"}'
    assert parse_edits(reply) == [{"path": "app.py", "old": "value = 1", "new": "value = 2"}]


def test_stale_search_returns_nearby_actual_source_without_editing(tmp_path):
    source = tmp_path / "calc.py"
    original = b"limit = 9\ndef update_counter(counter):\n    return counter + 2\n"
    source.write_bytes(original)
    with pytest.raises(EditTargetError, match="Nearby source") as caught:
        apply_edits(tmp_path, [{"path": "calc.py", "old": "    return counter + 1",
                               "new": "    return counter + 3"}])
    assert "return counter + 2" in str(caught.value)
    assert source.read_bytes() == original


def test_block_prompt_shows_parseable_output_contract():
    class FormatCheckingProvider:
        def complete(self, prompt):
            lines = prompt.splitlines()
            start = lines.index("FILE: relative/path")
            assert lines[start + 1:start + 6] == [
                "<<<<<<< SEARCH",
                "exact existing text",
                "=======",
                "replacement text",
                ">>>>>>> REPLACE",
            ]
            return ModelResponse(
                "\n".join(["FILE: app.py", "<<<<<<< SEARCH", "value = 1",
                           "=======", "value = 2", ">>>>>>> REPLACE"]),
                "fake", 10, 4, 14, "stop",
            )

    assert generate_edits(
        FormatCheckingProvider(), "a synthetic value regression", "incorrect constant",
        {"app.py": "value = 1\n"},
    ) == [{"path": "app.py", "old": "value = 1", "new": "value = 2"}]


def test_duplicate_edit_fingerprint_ignores_line_ending_spelling():
    from bugbot.core.orchestrator import _edit_fingerprint

    one = [{"path": "app.py", "old": "a\r\nb", "new": "c\r\nd"}]
    two = [{"new": "c\nd", "old": "a\nb", "path": "app.py"}]
    assert _edit_fingerprint(one) == _edit_fingerprint(two)


def test_stale_multiline_search_shows_best_current_span_without_applying(tmp_path):
    path = tmp_path / "app.py"
    original = (
        "def first():\n    begin()\n    unrelated()\n"
        "def second():\n    begin()\n    keep_context()\n"
        + "".join(f"    actual_step_{i}()\n" for i in range(12))
        + "    end()\n"
    )
    path.write_bytes(original.encode())
    old = "    begin()\n    keep_context()\n" + "".join(
        f"    speculative_step_{i}()\n" for i in range(12)
    ) + "    end()"
    with pytest.raises(EditTargetError, match="Nearby source") as caught:
        apply_edits(tmp_path, [{"path": "app.py", "old": old, "new": "    return 1"}])
    feedback = str(caught.value)
    assert "actual_step_11()" in feedback
    assert "def first():" not in feedback
    assert "smallest unique SEARCH span" in feedback
    assert path.read_bytes() == original.encode()
