import tempfile
import unittest
from pathlib import Path

from bugbot.core.errors import PatchError
from bugbot.patches.edit import apply_edits, parse_edits
from bugbot.repository.context import select_evidence


class EditTests(unittest.TestCase):
    def repo(self):
        d = tempfile.mkdtemp(); p = Path(d)
        (p / "calc.py").write_text("def add(a, b):\n    return a - b\n")
        return p
    def test_exact_edit_applies(self):
        p = self.repo()
        changed = apply_edits(p, parse_edits('{"edits":[{"path":"calc.py","old":"return a - b","new":"return a + b"}]}'))
        self.assertEqual(changed, ["calc.py"])
        self.assertIn("a + b", (p / "calc.py").read_text())
    def test_wrong_match_gives_helpful_error(self):
        p = self.repo()
        with self.assertRaises(PatchError) as ctx:
            apply_edits(p, [{"path": "calc.py", "old": "return a * b", "new": "x"}])
        self.assertIn("exactly", str(ctx.exception))
    def test_path_escape_blocked(self):
        p = self.repo()
        with self.assertRaises(PatchError):
            apply_edits(p, [{"path": "../x.py", "old": "a", "new": "b"}])

class ContextTests(unittest.TestCase):
    def test_relevant_file_ranked_and_budget_capped(self):
        files = {f"mod{i}.py": "x" * 5000 for i in range(30)}
        files["calc.py"] = "def add(a,b): return a-b  # add wrong"
        ev = select_evidence(files, "add is wrong in calc", budget_chars=10000)
        self.assertIn("calc.py", ev)
        self.assertLessEqual(sum(len(v) for v in ev.values()), 10000)



def test_edit_preserves_crlf_and_rejects_entire_set_if_invalid(tmp_path):
    import pytest

    from bugbot.core.errors import PatchError
    from bugbot.patches.edit import apply_edits, parse_edits

    path = tmp_path / "app.py"
    path.write_bytes(b"def f():\r\n\treturn 1\r\n")
    edits = parse_edits(
        "FILE: app.py\r\n<<<<<<< SEARCH\r\n\treturn 1\r\n=======\r\n"
        "\treturn 2\r\n>>>>>>> REPLACE\r\n")
    with pytest.raises(PatchError, match="Incomplete"):
        parse_edits("FILE: app.py\n<<<<<<< SEARCH\nreturn 1\n=======\nreturn 2\n"
                    ">>>>>>> REPLACE\nFILE: app.py\n<<<<<<< SEARCH\nreturn 2")
    bad = {"path": "../app.py", "old": "1", "new": "3"}
    with pytest.raises(PatchError):
        apply_edits(tmp_path, [*edits, bad])
    assert path.read_bytes() == b"def f():\r\n\treturn 1\r\n"
    assert apply_edits(tmp_path, edits) == ["app.py"]
    assert path.read_bytes() == b"def f():\r\n\treturn 2\r\n"


def test_traceback_anchors_precede_keyword_heavy_windows():
    from bugbot.repository.context import _windows

    symbols = {f"related_{i}" for i in range(30)}
    decoy = " ".join(sorted(symbols))
    lines = [decoy if i % 25 == 0 else "filler" for i in range(300)]
    lines[288] = "raise ExactFailure()"
    output = _windows("\n".join(lines), set(), 400, symbols, {288})
    assert "raise ExactFailure()" in output
    assert len(output) <= 400


def test_failing_node_focus_excludes_unrelated_test_symbols():
    from bugbot.repository.context import _failing_python_test_context

    path = "tests/test_example.py"
    text = "from example import Wanted\n\ndef test_target():\n    assert Wanted()\n\ndef test_noise():\n    unrelated()\n"
    focused, anchors = _failing_python_test_context(
        {path: text}, f"FAILED {path}::test_target - AssertionError",
    )
    assert "Wanted" in focused
    assert "unrelated" not in focused
    assert anchors == [(path, 2)]
