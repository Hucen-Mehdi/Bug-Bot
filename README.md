# Bug-Bot

## Repair from a repository URL

```sh
python -m bugbot auto https://github.com/owner/repository
```

Start Docker and supply `OPENMO_API_KEY` through the environment or a local
`.env` file. Running this command on a reproduced failure uses OpenMo
DeepSeek V4 Pro with high reasoning. The estimated budget is limited to
$0.20 per run, or a lower `BUGBOT_MAX_COST_USD` setting. The estimate uses
the loop's conservative DeepSeek rate table. No model is called if no
failure reproduces. Only run projects you are authorized to send to the
model provider. Repository excerpts and test output can leave the machine.

The command checks supported root manifests and runs pytest, Node's built-in
test runner or Go tests. The first suite with repeatable failures goes to
the repair loop. A new isolated container checks the candidate with the
original test command. A verified result includes a Git-checked `fix.diff`.
Look under `.bugbot/runs` or `BUGBOT_WORKSPACE_ROOT/runs` for the JSON report,
events and verification output. Keep run directories private.

Cloning and dependency installation normally need network access. Set
`BUGBOT_OFFLINE_SETUP=1` to restrict setup to cached images and dependencies.
Tests and repair commands run without networking. The command does not
mine issues, publish pull requests, or modify the upstream repository.
Custom test runners and nested packages may need separate support.


Bug-Bot is an automated bug-fixing agent. Given a Git repository, a bug
description and a test command that reproduces the bug, it:

1. clones the repository into an isolated workspace,
2. runs the test command in a locked-down Docker sandbox to confirm the
   failure really reproduces (the expected failure text must appear),
3. inspects the source tree and detects its languages,
4. asks an LLM (NVIDIA-hosted model) to diagnose the bug and generate a
   unified-diff patch,
5. validates the patch (allow-listed files only, no secret files, no path
   traversal), applies it, and re-runs the tests in the sandbox,
6. rolls the patch back automatically if verification fails, retries up to
   a configurable number of attempts, and
7. optionally commits the verified fix to a new branch and opens a pull
   request with the GitHub CLI (`gh`).

Every run is recorded as JSON so results can be inspected afterwards.

## Requirements

- Python 3.10 or newer
- Docker (for the test sandbox)
- Git
- GitHub CLI (`gh`), only if you use `--publish-pr`
- An NVIDIA API key for the model gateway

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt        # runtime dependencies
# or, for development and tests:
pip install -r requirements-dev.txt
cp .env.example .env                   # then edit .env
```

Set at least these values in `.env` (never commit `.env`):

```ini
NVIDIA_API_KEY=your-key-here
NVIDIA_MODEL=your-model-id
```

Optional settings (see `.env.example`): `BUGBOT_MODEL_PROVIDER`,
`NVIDIA_BASE_URL`, `BUGBOT_MAX_ATTEMPTS`, `BUGBOT_MAX_COST_USD`,
`BUGBOT_REQUEST_TIMEOUT`, `BUGBOT_WORKSPACE_ROOT`, `BUGBOT_LOG_LEVEL`.

## Usage

### Modular package (recommended)

```bash
python -m bugbot --help
python -m bugbot --version

# What would Bug-Bot look at in this checkout?
python -m bugbot inspect .
python -m bugbot languages .

# Fix a bug (no pull request):
python -m bugbot run https://github.com/owner/repo \
    "replace() returns the wrong value for negative counts" \
    --test-command "python -m pytest tests/test_replace.py -q" \
    --expected-failure "AssertionError"

# Same, but open a pull request after a verified fix:
python -m bugbot run https://github.com/owner/repo "<bug description>" \
    --test-command "<reproducing command>" \
    --expected-failure "<text in the failing output>" \
    --publish-pr --pr-base main
```

Useful options: `--image` selects the Docker sandbox image
(default `python:3.12-slim`). The command prints the run record as JSON and
exits `0` only when the fix is verified (and the pull request, if requested,
was created).

If the package is installed (`pip install .`), the same CLI is available as
`bugbot ...`.

### Legacy single-file agent

`agent.py` is the original self-contained implementation and still works:

```bash
python3 agent.py --help
```

deprecation warning and refuses to run unless you explicitly pass
`--i-know-this-is-a-draft`. Prefer `agent.py` or the `bugbot` package.

### Benchmark task validation

`validate.py` checks that a benchmark task is sound: its tests must fail on
the parent of the fix commit and pass on the fix commit itself, repeatedly.

```bash
python3 validate.py --help
python3 validate.py tasks/more-itertools-replace.json
python3 validate.py tasks/more-itertools-replace.json --runs 5
```

Exit codes: `0` valid task, `1` invalid task, `2` usage/file error.
Logs are written under `logs/<task-id>/`.

## Tests

```bash
python3 -m pytest -q
# or, without pytest installed:
python3 -m unittest discover -s tests -v
```

## Architecture

```text
bugbot/
  cli.py               Command-line interface (python -m bugbot)
  core/
    config.py          Settings from environment / .env, with validation
    errors.py          Typed BugBotError hierarchy
    orchestrator.py    End-to-end run: clone -> reproduce -> diagnose ->
                       patch -> verify -> rollback/retry -> optional PR
    state.py           Run lifecycle state machine
  diagnosis/
    analyzer.py        LLM diagnosis of the failing test
  execution/
    sandbox.py         Docker sandbox (no network, dropped capabilities,
                       CPU/memory/PID limits, read-only root where possible)
    test_runner.py     Runs test commands and captures results
  github/
    pull_requests.py   Branch push + PR creation via the gh CLI
  models/
    gateway.py         Model gateway with usage/cost tracking
    providers/nvidia.py  NVIDIA chat-completions provider
  patches/
    parser.py          Unified-diff parsing and safety validation
    generator.py       LLM patch generation
    apply.py           Patch application (git apply with checks)
    rollback.py        Reverse-apply rollback of a failed patch
  repository/
    manager.py         Cloning and workspace management
    inspector.py       Source-file discovery (secret files excluded)
    language.py        Language detection from file extensions
  storage/
    run_store.py       JSON run records
  validation/
    verifier.py        Post-patch verification
agent.py               Legacy single-file agent (still supported)
validate.py            Benchmark task validator
tasks/                 Example benchmark tasks
tests/unit/            Unit tests (unittest style, pytest-compatible)
```

## Safety notes

- Test commands from target repositories run only inside Docker with
  `--network none`, `--cap-drop ALL`, `no-new-privileges`, and CPU, memory
  and PID limits.
- Patches are restricted to allow-listed source files; paths outside the
  repository, absolute paths and secret-like files (`.env`, keys, tokens)
  are rejected.
- A patch that does not make the tests pass is rolled back by reverse
  application; Bug-Bot never runs `git reset --hard` on your checkout.
- API keys are read from the environment, are never printed, and are hidden
  from object representations and logs.
- Pull requests are only created when you explicitly pass `--publish-pr`.

## Status

The modular `bugbot` package is the actively developed implementation.
`agent.py` remains as a working single-file fallback. Live end-to-end runs
depend on Docker, network access to the model provider and a valid API key,
so they are not exercised by the unit test suite. The live smoke check
(`python -m bugbot smoke`) runs in GitHub Actions and needs a repository
secret named exactly `NVIDIA_API_KEY`.

## Current limitations

This is a foundation, not the finished multi-agent system. In particular:

- The $2-per-bug budget is configured (`BUGBOT_MAX_COST_USD`) and token usage is tracked, but hard budget enforcement in the model gateway is not yet implemented.
- There is one orchestrator and one model provider; planner/tool-layer separation, long-run memory and two-model evaluation are future work.
- Multi-language support is limited to language detection and whatever test command/image you supply; per-language tooling is not built in yet.
- Issue text and repository content are untrusted input; treat prompt-injection hardening as ongoing work, not a solved problem.
- The 50-bug benchmark, solve-rate/cost/time evaluation and live open-source PR phase have not been built yet.
