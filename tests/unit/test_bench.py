import json, tempfile, unittest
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
        results.write_text(json.dumps({"task_id": "t1"}) + "\n")
        class Fake:
            def run(self, *a, **k):
                return {"status": "completed", "model_usage": {"cost_usd": 0.1, "total_tokens": 5}}
        tasks = [{"id": "t1", "repo": "r", "test": "t"}, {"id": "t2", "repo": "r", "test": "t"}]
        summary = run_bench(lambda: Fake(), tasks, results)
        self.assertEqual(summary["tasks"], 1)
        self.assertEqual(summary["solved"], 1)
