import tempfile, unittest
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

class EvidenceBudgetTests(unittest.TestCase):
    def test_default_budget_is_24000_and_per_file_capped(self):
        # Offline dev-set measure (2026-12-25): 24k budget / 3k per file
        # gave file recall 33/34 vs 31/34 at 48k/12k, half the prompt.
        files = {f"mod{i}.py": ("def f%d():\n    return %d\n" % (i, i)) * 400
                 for i in range(30)}
        ev = select_evidence(files, "f3 is wrong")
        self.assertLessEqual(sum(len(v) for v in ev.values()), 24000)
        self.assertTrue(all(len(v) <= 3000 for v in ev.values()))


class LooseFormatTests(unittest.TestCase):
    def test_fenced_old_new_pair(self):
        from bugbot.patches.edit import parse_edits
        txt = "FILE: src/a.py\n```python\nx = 1\n```\n```python\nx = 2\n```"
        self.assertEqual(parse_edits(txt), [{"path": "src/a.py", "old": "x = 1", "new": "x = 2"}])

    def test_python_literal_edits(self):
        from bugbot.patches.edit import parse_edits
        txt = "{'edits': [{'path': 'a.py', 'old': 'x=1', 'new': 'x=2'}]}"
        self.assertEqual(parse_edits(txt)[0]["new"], "x=2")

    def test_generator_retries_on_unparseable(self):
        from bugbot.patches.generator import generate_edits
        class R:  # noqa
            def __init__(self, c): self.content = c
        class G:
            def __init__(self): self.n = 0
            def complete(self, prompt):
                self.n += 1
                return R("sorry, no edit") if self.n == 1 else R(
                    "FILE: a.py\n<<<<<<< SEARCH\nx=1\n=======\nx=2\n>>>>>>> REPLACE")
        self.assertEqual(generate_edits(G(), "bug", "diag", {})[0]["new"], "x=2")


class FuzzyApplyTests(unittest.TestCase):
    def test_paraphrased_old_text_applies(self):
        import tempfile
        from pathlib import Path
        from bugbot.patches.edit import apply_edits
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "a.py"
            f.write_text("def f():\n    return 1  # old\n\ndef g():\n    return 2\n")
            apply_edits(Path(d), [{"path": "a.py", "old": "def f():\n    return 1",
                                   "new": "def f():\n    return 10"}])
            self.assertIn("return 10", f.read_text())
