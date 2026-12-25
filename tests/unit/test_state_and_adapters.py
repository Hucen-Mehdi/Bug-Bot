import tempfile
import unittest
from pathlib import Path

from bugbot.repository.adapters import detect_adapter, image_tag
from bugbot.storage.state import RunStateStore


class StateTests(unittest.TestCase):
    def test_snapshot_and_events_survive(self):
        root = Path(tempfile.mkdtemp())
        store = RunStateStore(root, "abc123")
        store.event("started", {"x": 1})
        store.snapshot({"run_id": "abc123", "status": "running"})
        loaded = RunStateStore.load(root, "abc123")
        self.assertEqual(loaded["status"], "running")
        self.assertIn("started", (root / "abc123" / "events.jsonl").read_text())

    def test_same_state_retry_is_noop(self):
        from bugbot.core.state import RunLifecycle, RunState
        lifecycle = RunLifecycle()
        for state in (RunState.CLONING, RunState.REPRODUCING,
                      RunState.ANALYZING, RunState.PATCHING):
            lifecycle.transition(state)
        lifecycle.transition(RunState.PATCHING)  # must not raise
        self.assertEqual(lifecycle.state, RunState.PATCHING)

class AdapterTests(unittest.TestCase):
    def test_detect_and_tag(self):
        root = Path(tempfile.mkdtemp())
        (root / "go.mod").write_text("module x\n")
        self.assertEqual(detect_adapter(root), "go")
        self.assertTrue(image_tag(root, "go").startswith("bugbot-prepare-go:"))
