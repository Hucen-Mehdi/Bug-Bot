from unittest.mock import Mock

import pytest

from bugbot.core import repo_repair
from bugbot.core.config import Settings
from bugbot.core.errors import BudgetExceededError, PatchError
from bugbot.models.budget import Budget
from bugbot.patches.edit import apply_edits


def test_automatic_repair_never_initiates_a_model_for_green_suite(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    settings = Settings(
        provider="fake", model="fake", api_key="", base_url="https://example.invalid",
        max_attempts=3, max_cost_usd=2, request_timeout_s=10,
        workspace_root=tmp_path, log_level="INFO",
    )
    monkeypatch.setattr(repo_repair, "clone_repository", lambda *args, **kwargs: repo)
    monkeypatch.setattr(repo_repair.subprocess, "check_output", lambda *args, **kwargs: "abcd\n")
    monkeypatch.setattr(repo_repair, "scan_checkout", lambda *args, **kwargs: [
        {"language": "python", "status": "tests_passed"},
    ])
    model = Mock()
    monkeypatch.setattr(repo_repair, "Orchestrator", model)
    report = repo_repair.repair_repository("https://github.com/sample/project", settings)
    assert report["status"] == "no_reproduced_failure"
    assert report["model_requests"] == 0
    model.assert_not_called()


@pytest.mark.parametrize("filename", ["test.js", "test-calc.mjs", "calc-test.cjs", "calc.test.mjs"])
def test_auto_discovered_node_test_names_are_protected(tmp_path, filename):
    path = tmp_path / filename
    path.write_text("assert(x === 1);")
    with pytest.raises(PatchError, match="protected"):
        apply_edits(tmp_path, [{"path": filename, "old": "1", "new": "2"}])


def test_budget_counts_missing_usage_before_admitting_a_new_call():
    budget = Budget(2.0, "unpriced-model", 100_000)
    for _ in range(4):
        budget.charge(budget.reserve(1000))
    assert 1.6 < budget.spent_usd < 2.0
    with pytest.raises(BudgetExceededError):
        budget.reserve(1000)
