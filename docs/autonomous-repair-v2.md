# Autonomous repair V2

V2 is an opt-in path. The existing run and bench commands keep their previous behavior.
The controller handles an existing test failure in a root-level pytest, Node test runner
or Go module project. An issue with no failing test still needs a reproducer.

## Working locally

Use a public GitHub HTTPS URL. The scan command never initializes a model.

    python -m bugbot scan https://github.com/OWNER/REPO

By default, dependency installation runs in a temporary network-enabled Docker
container with a disposable source copy. Treat dependency installation as untrusted
code execution. Use a disposable machine or restrict egress for unfamiliar projects.
To skip setup, pre-load the local images and use the following form.

    python -m bugbot scan https://github.com/OWNER/REPO --offline-deps --python-image LOCAL_PYTEST_IMAGE

The initial clone still needs GitHub access. The test container runs without network
access and has a read-only checkout. The two observations must agree on failing test
names. Missing dependencies, empty suites and flaky failures do not start a repair.

## Repair and resume

Use a configured Gemini project or the scripted fake provider. V2 rejects the NVIDIA
provider and disables automatic provider fallback. Check the project's billing tier
before making live calls. The program cannot certify free-tier billing from a key.
Keep credentials outside the repository and out of run reports.

    python -m bugbot repair https://github.com/OWNER/REPO
    python -m bugbot resume RUN_ID

The repair command starts with its own scan. It handles the first confirmed suite.
It selects numbered source windows from stack frames and symbols referenced by failing
tests. The model may then use search, read, edit and test actions. The test command
comes from the language adapter. The review step is deterministic. No push or PR
is performed.

The workspace is BUGBOT_WORKSPACE_ROOT/v2/RUN_ID. It contains sensitive local
artifacts including source, SQLite state, model replies and test output. Do not
publish this directory. After a crash, the directory name is the resume ID.
An active writer holds a SQLite lease. On resume the controller checks the source,
test tree, commit, Docker image ID and model. It reconstructs read and edit state
using recorded actions, matching prompt hashes and cached verification results.
It stops on replay divergence. A call interrupted before a reply was saved can
require another request. Its reservation and request count are retained.
A quota error or provider outage pauses the run for explicit resume. Retain its
Docker image. No automatic background retry is scheduled.

A verified run exports verified.diff. The original checkout stays unchanged.
Verification requires exit code zero plus explicit passes for the reproduced
failures and the baseline passes the adapter could identify. This covers the
selected suite only. It does not prove behavior beyond those tests.

The time target is 300 active seconds, excluding pauses. It is not a process-wide
watchdog. The request cap is min(12, max_attempts + 6), including failed calls.
The estimate is capped before dispatch at the lower of the configured limit
and USD 2 per run. Prices are shadow estimates, not provider billing controls.

## Reproduce the offline checks

Use the project's test environment with Git and Docker Desktop running Linux
containers. Preload node:20-slim, golang:1.22, python:3.12-slim and an image with
pytest installed. The following PowerShell variables apply to the current shell.

    $env:BUGBOT_DOCKER_TESTS = "1"
    $env:BUGBOT_PYTEST_IMAGE = "bugbot-recovery-python:with-dev"
    python -m pytest -o addopts="" tests/unit tests/integration/test_v2.py -q

The three integration repositories and edits are synthetic. They exercise discovery,
verification and patch export without making live model calls. They do not measure
the real-bug solve rate.
