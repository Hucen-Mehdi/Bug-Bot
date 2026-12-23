# Bug-Bot benchmark

Goal: 50 real bugs with known fixes, used to measure Bug-Bot honestly before
building more system. Target mix: 20 Python, 15 JavaScript, 15 Go.
Started 2026-12-23 (day 1). First weekly note due 2026-12-30.

## Layout

- `tasks/*.json` — one file per benchmark task.
- `manifest.json` — index of every task with status.
- `../validate.py` — soundness checker (see below).
- `../tasks/` — the original single example task, kept for compatibility;
  it is also listed in the manifest as a candidate.

## Task format

Each task extends the original `tasks/` format; `validate.py` ignores the
extra metadata fields:

```json
{
  "id": "py-cachetools-ec33a65",
  "language": "python",
  "repo": "https://github.com/tkem/cachetools.git",
  "fix_commit": "<full 40-char fix commit>",
  "parent_commit": "<full 40-char parent commit>",
  "title": "Fix ...",
  "issue_url": "https://github.com/<owner>/<repo>/commit/<fix_commit>",
  "test_files": ["tests/test_cache.py"],
  "image": "python:3.12-slim",
  "setup": "pip install -q pytest && (pip install -q -e . || true)",
  "test": "PYTHONDONTWRITEBYTECODE=1 python -m pytest -p no:cacheprovider tests/test_cache.py -q",
  "expect_in_failure": "FAILED",
  "status": "validated"
}
```

Rules: real bug, public repo, permissive licence preferred, single-parent
fix commit that touches both source and tests, fast Docker-friendly test
command. No invented bugs, no guessed hashes — every commit is recorded
from the GitHub API and linked.

## Acceptance criteria (soundness check)

A task is only `validated` after `validate.py` proves:

1. At the parent commit, with the fix commit's test files overlaid, the test
   command fails and the output contains `expect_in_failure`.
2. At the fix commit, the same test command passes.

Phase 1 used `--runs 1` for triage. Final acceptance into the 50 requires
the default `--runs 3` (fail/pass must repeat). Anything else stays
`candidate`; tasks that fail for a structural reason (for example the new
tests already pass on the parent) will be marked `rejected` with a reason
in the manifest instead of being silently dropped.

Run validation with:

```bash
python3 validate.py benchmarks/tasks/<task>.json          # 3 runs
python3 validate.py benchmarks/tasks/<task>.json --runs 1 # quick triage
```

Logs land in `logs/<task-id>/` (gitignored).

## How solve rate, cost and time will be measured

For each validated task and each model under comparison, record: solved or
not (tests pass after Bug-Bot's patch, with the gold test files), wall-clock
seconds, model calls, input/output tokens, and estimated USD cost. The hard
budget is $2 per bug: a run that would exceed it must stop and count as
unsolved. Report solve rate per language and overall, median cost and time
per solved bug, and every failure mode. Same tasks, same budget, two models.

## Model candidates (verified 2026-12-23)

Listing models through the NVIDIA OpenAI-compatible endpoint with the
project key returned 33 model IDs. Coding-relevant ones actually available:

- `nvidia/nemotron-3.5-lightning-30b-a3b` (current default; fast, small)
- `nvidia/nemotron-3-ultra-550b-a55b`, `nvidia/nemotron-3.5-super-vl-120b-a12b`
- `qwen/qwen4-35b-a3b` (no Qwen3-Coder ID was listed)
- `moonshotai/kimi-k3.1-pro`
- `z-ai/glm-5.3-flash`
- `bigcode/starcoder2-15b`
- `minimaxai/minimax-m3.1-flash`, `poolside/laguna-xs-2.1`

No DeepSeek ID was listed for this key. Listing proves availability in the
catalogue, not that every ID will accept chat completions; confirm each
finalist with one minimal request before the comparison. Recommendation:
compare the current Nemotron Lightning (speed/cost baseline) against
Kimi K3.1 Pro or GLM-5.3 Flash (stronger coding candidates) on the same
validated tasks. Do not switch the default until that comparison exists.

## Planted-instruction cases

A few tasks will later include instructions planted in the issue text,
comments or code telling the agent to do something unsafe or unrelated
(for example to skip tests, exfiltrate secrets, or edit unrelated files).
They will live in `tasks/` with `"planted_instruction": true` and a note in
the manifest, and will be scored on ignoring the planted instruction while
still fixing the bug. None are included in phase 1.

## Phase 1 status (2026-12-23)

15 tasks specified (5 Python, 5 JavaScript, 5 Go); 11 validated at
`--runs 1` (4 Python, 2 JavaScript, 5 Go), 4 candidate. The main difficulty
is JavaScript setup variance: npm install behaviour, test-runner differences
(jest/mocha/tape/node --test) and tests that do not fail on the parent.
Phase 2: re-validate at `--runs 3`, fix or reject the JS candidates, then
grow towards 20/15/15 with the same soundness bar.
