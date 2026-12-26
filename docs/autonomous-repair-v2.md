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

## Runtime diagnosis and offline evaluation

The repair controller takes one extra networkless diagnostic run after reproduction
when there is time left. The cap is 35 seconds, leaving 60 seconds for repair.
A timeout, missing trace, or different failing test set leaves static ranking in
place. The journal stores the trace for replay. Verification uses the original
command without instrumentation.

Python traces repository lines during pytest test calls and samples up to two
neighbors on each side. Only passing neighbor calls count as controls. The probe
records line numbers, function starts, hit counts, last event order, exception
class names and exit flags. It does not inspect arguments, return values or locals.
The rank combines Ochiai suspiciousness with exception, decision and exit evidence.
Only one runtime location per function competes for the three source windows.
Direct traceback evidence keeps priority. The results are hypotheses, not causal proof.
Node uses file coverage and Go uses covered statement blocks for the entire suite.
These summaries do not distinguish failing from passing paths.

### Dev-only comparison, 2026-12-26

Use a fresh ignored output directory and a local snapshot cache with one bare Git
object store per task. From the repository root run the three phases in order.

    $cache = "../Bug-Bot/logs/snapshots"
    $image = "bugbot-recovery-python:with-dev"
    $out = "logs/trace-dev"
    python -m benchmarks.tools.trace_eval --cache $cache --image $image --out $out baseline
    python -m benchmarks.tools.trace_eval --cache $cache --image $image --out $out trace
    python -m benchmarks.tools.trace_eval --cache $cache --image $image --out $out score

The evaluator selects Python dev entries only, uses the parent tree with pinned
tests, and runs the original suite before tracing. The scorer freezes both sets
of predictions before inspecting historical hunk coordinates. It counts each
distinct source line once, taking the smaller visible line count per pair.
Insertion-only hunks use the preceding line as an approximate location.

| Dev task | Static | With trace |
| --- | --- | --- |
| py-cachetools-ec33a65 | miss | miss |
| py-click-7e2545f | miss | miss |
| py-mistune-b3aa5b9 | miss | miss |
| py-parse-2c69194 | miss | changed line |
| py-sqlparse-bb3c50a | miss | miss |
| py-tenacity-b6201ec | miss | miss |
| py-boltons-f387b64 | changed line | changed line |
| py-schema-d81871b | changed line | changed line |
| py-schema-481f2ee | miss | insertion anchor |

Each method exposed 444 scored lines in total. Historical old-line coverage rose
from 4/52 to 6/52. Task hits rose from 2/9 to 3/9 on old lines alone, or 2/9 to
4/9 including insertion anchors. The nine extra Docker runs took 29.62 seconds
in total. No model or patch generation was used. This sample cannot establish a
solve rate or generalization to unseen repositories.

Excluded on import or dependency errors in the offline image were py-jinja-66587ce,
py-marshmallow-5761bea, py-packaging-cf2cdf0, py-python-dotenv-f215c02 and
py-boltons-6270b5e. The latter mixed import errors and functional failures.
