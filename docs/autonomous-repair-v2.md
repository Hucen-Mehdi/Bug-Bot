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

V2 supports Gemini, NVIDIA Lightning and the scripted fake provider.
For automatic failover, start with gemini-helium and set
BUGBOT_NEMOTRON_FALLBACK=1 with NVIDIA_API_KEY available.
On a timeout, connection failure, HTTP 429 or server error, the run switches
once to nvidia/nemotron-3.5-lightning-30b-a3b. The switch persists on resume.
Both providers share the run deadline, request limit and cost cap.
Authentication failures and rejected patches do not trigger a switch.
Check both accounts' billing tiers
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

## Deeper Python investigation, 2026-12-26

The Python probe adds direct in-project call edges, successive line events within
one frame, and coarse return categories. Each observation is counted once per test.
A branch contrast requires a decision line and a different observed control path.
Return categories are compared within a function. They never include the actual
number, boolean, text, container elements, argument values or locals. Unknown
objects are opaque. No model is needed. Treat the records as untrusted hints.
Tracing misses native calls, other processes, and work on other threads.

V2 adds up to three bounded investigation notes. It retains the previous window
selection because replacing windows with contrast-ranked alternatives lost a hit.
The experimental replacement is available only in the evaluation command.

### Paired offline Python dev evaluation

The baseline probe came from 1f74323. Both versions used the same pinned parent
source, test overlay, image per task, unchanged suite and matched control counts.
The comparison cropped each pair to the smaller visible line count. There were
690 lines per arm. No holdout cases or inference requests were used.

| Metric | Previous | Default with notes | Experimental replacement |
| --- | ---: | ---: | ---: |
| Tasks with a historical location hit | 5/13 | 5/13 | 4/13 |
| Tasks with an exact old-line hit | 4/13 | 4/13 | 4/13 |
| Old lines visible | 14/78 | 14/78 | 15/78 |

The experimental ranking gained Click, lost Parse and lost the insertion anchor
on py-schema-481f2ee. Default retained Packaging, Parse, Boltons f387b64 and
both Schema tasks. Probe times totaled 48.94 s before and 45.68 s after. These
are single observations, not speedup evidence. No improvement in repair rate
has been measured.

The expanded dependency image recovered Marshmallow, Packaging, Jinja and
python-dotenv. The last also needed its own CLI entry point. Boltons 6270b5e
remains excluded due to mixed failures including an import of an absent symbol
from the parent package. No mock or replacement code was added to that package.

### Environment and reruns

Use the CPython 3.12 Linux x86-64 dev image above and a local wheel directory.
The requirements lock is for the five additional packages. Download and verify
the wheels separately from benchmark execution.

    python -m pip download --only-binary=:all: --no-deps --require-hashes --platform manylinux2014_x86_64 --python-version 312 --implementation cp --abi cp312 -r benchmarks/tools/trace-requirements.txt -d logs/deep-wheels
    Copy-Item benchmarks/tools/trace-requirements.txt logs/deep-wheels/requirements.txt
    docker build --network=none --pull=false -f benchmarks/tools/trace.Dockerfile -t bugbot-trace:offline-v2 logs/deep-wheels

For projects requiring an installed console script, use a disposable container
based on the above image with a disposable parent source copy, excluding .git
and credentials, at /workspace. With networking off, run the following there
and commit that container as a local image. Do not install from the fixing revision.

    python -m pip install --no-index --no-deps --no-build-isolation -e .

In this session logs/trace-images.json maps py-python-dotenv-f215c02 to
bugbot-trace:offline-cli. Use fresh output directories for changed inputs.
The following command sequence compares evidence using the current collector
with the extra observations omitted in the trace arm. For historical probe
timings, run baseline and trace from the previous checkout with the matching
local image per task, then run deep and compare here. The scorer alone uses
historical source hunk coordinates after both predictions are frozen.

    $opts = @("--cache","../Bug-Bot/logs/snapshots","--out","logs/new-pair","--image","bugbot-trace:offline-v2","--image-map","logs/trace-images.json")
    python -m benchmarks.tools.trace_eval @opts baseline
    python -m benchmarks.tools.trace_eval @opts trace
    python -m benchmarks.tools.trace_eval @opts deep
    python -m benchmarks.tools.trace_eval @opts compare
    python -m benchmarks.tools.trace_eval @opts compare --rerank

## Hypothesis investigation at 920feef

New runs check whether a branch destination, call target or return category
observed in failures is absent in passing controls at the same site. They drop
shared outcomes, capped traces and observations without controls. The first two
source windows retain their original order. A supported alternative can occupy
the third. After a failed verification the controller can inspect an unseen
alternative before the next model turn. Old journals keep their original prompts.

Reproduce the comparison using the cached paired dev traces from the previous
section, without executing any models or tests against the target projects.

    python -m benchmarks.tools.trace_eval @opts compare --hypotheses

The evaluator replays the same deep observations for both arms. In hypotheses.json
the previous field is the 7ee6674 selection and deep is the hypothesis selection.
The timing fields describe the shared saved probe, not new profiling runs.

| Metric on 13 Python dev tasks | Previous | Hypotheses |
| --- | ---: | ---: |
| Scored source lines | 683 | 683 |
| Tasks with an old-line or insertion hit | 5 | 6 |
| Tasks with an old-line hit | 4 | 5 |
| Historical old lines covered | 14/78 | 19/78 |

Click gained four old lines and was the only additional task hit. Boltons f387b64
gained one old line but lost two insertion anchors. All five earlier task hits
remained. The evaluator generated 38 leads across 12 tasks. A second replay
produced identical results. This measures localization only. The counterexamples
are sampled passing tests and cannot establish causality. The after-failure
path was exercised by unit tests, not live repairs.

## Saved action replay

Run from the root with an ignored directory containing results.jsonl, history and
runs-state, plus the bare snapshot cache. Use a fresh output path.

    python -m benchmarks.tools.repair_replay --cache ../Bug-Bot/logs/snapshots --run logs/flash35-medium-d2a2f203d5 --image bugbot-trace:offline-v2 --out logs/new-replay.jsonl

For the same input histories, image and test settings, --resume-from accepts a
previous JSONL and marks copied rows as reused. It retries baseline blockers.
Only use trusted local results because old rows are not independently reverified.
Missing, duplicate and ambiguous histories stop the run. Task selection uses
the dev manifest, repository, issue description and original test command.
Patch directories are optional. Tests run in Docker with networking disabled.
New executions request verbose pytest reporting and require named passes for
the original failures and observed baseline passes. The Hypothesis cache lives
in container temporary storage.

Replaying a fixed action sequence can measure edit handling and test outcomes.
It cannot show how a model would respond to new evidence. A provider failure
without a recorded edit cannot be recovered by patch parsing.
