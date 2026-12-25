# Bug-Bot repo-link design

## Product contract

The intended input is a repository URL and, optionally, a ref or a requirement. A caller can provide a failing test to narrow the job. The default workflow should discover reproducible failures without asking the caller for a bug description or test command. A result distinguishes verified fixes, reproducible failures with no verified fix, unsupported layouts, infrastructure failures, and suites that completed without finding a failure.

The current scan covers supported root layouts and existing tests. Passing tests do not prove a repository is bug-free. Finding failures in passing suites requires a separate test discovery capability that derives assertions from documented behavior, invariants, or public interfaces. Keep those generated checks separate from the patch author until they have independently failed on the original commit.

## Implemented repo-only repair

Run the entry point with a public GitHub URL.

    python -m bugbot repair https://github.com/owner/repository

No bug description or test command is required. The command scans supported root layouts and sends the first reproducible failing suite to the repair worker using the same checkout and prepared image. It returns a local diff only after the original failing tests explicitly pass and the suite exits successfully. A scan without a reproduced failure makes no model calls and cannot claim the repository is bug-free.

The adapters cover pytest, Node's built-in test runner, and Go modules. JavaScript dependency preparation uses npm lockfiles with install scripts disabled. CommonJS dependencies are exposed through NODE_PATH. General ESM dependency resolution, custom test runners, and nested monorepo roots are outside this implementation. The repair worker uses the configured model and an estimated cap of at most USD 2 for the repair job, including retries.

## Workflow

1. Resolve the URL to a commit. Identify Python, JavaScript, and Go roots using manifests and known layouts. Select deterministic test commands. Partition monorepos by supported roots before scheduling scans.
2. Prepare dependencies in a bounded network-enabled container using a disposable source copy. Run tests without networking and without repository credentials. Classify test assertions separately from failures in checkout, dependency resolution, build, collection, timeout, or an empty suite.
3. Confirm the candidate failure twice. Record the exact test identity, runtime, original commit, expected behavior, and observed behavior. Hand that record directly to the repair pipeline with source excerpts from the failing stack and referenced symbols.
4. Generate a patch using a small, validated edit request. Give the model source ranges and stable anchors. Provide actual nearby text when an anchor is stale. Retest after each applied proposal and restore the workspace after a failed attempt.
5. Verify that the exact previously failing case ran and passed. Run the broader original suite, check that test files and configuration remain unchanged, and return a diff and test evidence. Require explicit publication approval.

## Cache and budget

Cache Git objects by canonical repository URL and commit. Cache prepared environments by an immutable base image digest, dependency inputs, adapter version, and isolation settings. Include the repository commit when the build or installation depends on source. Only reuse a cached result when the commit, runtime, and test command match. A cached patch must still pass verification against its exact base before reuse. A cold checkout or dependency build can take longer than a cache hit.

Track time and estimated shadow cost across the complete job. The model budget is at most USD 2 per bug, including retries and failed requests. Reserve the maximum permitted usage before each model request. Bound scanning per repository and carry one remaining time budget through checkout, setup, tests, and repair. Report unverified work when the budget is exhausted.

## Evaluation

Measure discovery separately from repair. Discovery records whether a test ran, whether an expected failure reproduced, and infrastructure failures by language. Repair records how many reproducible tasks reached each patch stage, how many original tests passed after the fix, and per-bug time and cost.

Start with disjoint synthetic fixtures for the three adapters and validated dev tasks. Preserve the holdout for evaluation. When the discovery and verification paths are stable, compare models with identical test evidence, settings, budgets, and task ordering. Report uncertainty and failed stages in addition to the solve rate.
