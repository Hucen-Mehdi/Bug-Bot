import json
import tempfile
import unittest
from pathlib import Path

from bugbot.bench import load_tasks, run_bench, summarise


class BenchTests(unittest.TestCase):
    def test_summary_numbers(self):
        rows = [{"solved": True, "cost_usd": 0.5, "seconds": 10},
                {"solved": False, "cost_usd": 1.5, "seconds": 30}]
        s = summarise(rows)
        self.assertEqual(s["solve_rate"], 0.5)
        self.assertEqual(s["total_cost_usd"], 2.0)
    def test_resumable_skips_done(self):
        root = Path(tempfile.mkdtemp()); results = root / "r.jsonl"
        class Fake:
            def run(self, *a, **k):
                return {"status": "completed", "model_usage": {"cost_usd": 0.1, "total_tokens": 5}}

        tasks = [{"id": "t1", "repo": "r", "test": "t"}, {"id": "t2", "repo": "r", "test": "t"}]
        expected = run_bench(lambda: Fake(), tasks, results)
        first, _ = results.read_text().splitlines()
        results.write_text(first + "\n")
        with self.assertRaises(FileExistsError):
            run_bench(lambda: Fake(), tasks, results)
        summary = run_bench(lambda: Fake(), tasks, results, resume=True)
        self.assertEqual(summary["tasks"], 2)
        self.assertEqual(summary["solved"], 2)
        self.assertEqual(summary["total_cost_usd"], expected["total_cost_usd"])
        with self.assertRaisesRegex(ValueError, "do not match"):
            run_bench(lambda: Fake(), tasks, results, resume=True,
                      settings_metadata={"model": "different"})

    def test_failed_task_reports_gateway_usage(self):
        root = Path(tempfile.mkdtemp()); results = root / "r.jsonl"
        class FakeBudget:
            spent_usd = 0.25
        class FakeGateway:
            total_tokens = 1234
            budget = FakeBudget()
        class Fake:
            gateway = FakeGateway()
            def run(self, *a, **k):
                raise RuntimeError("boom")
        tasks = [{"id": "t1", "repo": "r", "test": "t"}]
        run_bench(lambda: Fake(), tasks, results)
        row = json.loads(results.read_text().strip())
        self.assertFalse(row["solved"])
        self.assertEqual(row["tokens"], 1234)
        self.assertEqual(row["cost_usd"], 0.25)

class LoadAndSelectTests(unittest.TestCase):
    def _manifest(self, root):
        (root / "tasks").mkdir()
        (root / "tasks" / "t1.json").write_text(json.dumps(
            {"id": "t1", "repo": "https://github.com/a/b.git",
             "test": "pytest -q", "setup": "pip install pytest",
             "parent_commit": "aaa^", "fix_commit": "aaa",
             "test_files": ["tests/test_x.py"], "title": "fix x"}))
        (root / "manifest.json").write_text(json.dumps({"tasks": [
            {"id": "t1", "language": "python", "repo": "a/b",
             "status": "validated", "split": "dev"},
            {"id": "t2", "language": "go", "repo": "a/c",
             "status": "validated", "split": "holdout"}]}))
        return root / "manifest.json"

    def test_load_merges_task_details_and_split(self):
        from bugbot.bench import select_tasks
        root = Path(tempfile.mkdtemp())
        tasks = load_tasks(self._manifest(root), "dev")
        self.assertEqual([t["id"] for t in tasks], ["t1"])
        self.assertEqual(tasks[0]["test"], "pytest -q")
        self.assertEqual(tasks[0]["split"], "dev")
        self.assertEqual(select_tasks(tasks, ids=["t1"])[0]["id"], "t1")
        with self.assertRaises(ValueError):
            select_tasks(tasks, ids=["nope"])


def test_median_even_count():
    from bugbot.bench import summarise
    rows = [{"solved": False, "cost_usd": 0.0, "seconds": 273.3},
            {"solved": False, "cost_usd": 0.0, "seconds": 889.4}]
    assert summarise(rows)["median_seconds"] == 581.4


def test_parse_edits_tolerant():
    from bugbot.patches.edit import parse_edits
    assert parse_edits('```json\n{"edits":[{"file":"a.py","search":"x","replace":"y",}]}\n```')[0]["path"] == "a.py"
    assert parse_edits('Here: [{"path":"b.py","old":"1","new":"2"}] done')[0]["new"] == "2"


def test_benchmark_description_ignores_legacy_commit_subject():
    from bugbot.bench import benchmark_description

    task = {"title": "fix by rewriting the implementation", "test_files": ["tests/test_api.py"]}
    assert benchmark_description(task) == "Investigate the failing tests in tests/test_api.py."
    task["pre_fix_description"] = "The API returns an invalid status."
    assert benchmark_description(task) == task["pre_fix_description"]
