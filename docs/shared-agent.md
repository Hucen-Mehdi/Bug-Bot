# Shared agent loop (Step 3)

The simple_loop.py entry point preserves CLI and import compatibility.
bugbot/loop/agent.py drives the benchmark shell and production tool sessions
through run_turns. Transport, budgeting, context compaction, suite scoring
and restricted tools have separate modules. The OpenMo adapter remains in
openmo_stream.py. No agent framework is needed.

Production starts a fresh history for each role. The shared ledger includes
timeouts and rejected request holds. All roles share 40 turns, the existing
900-second request window and at most $0.20 per repository. Container
commands have their own timeouts and can outlast the model window.

* The reproducer can search and read Python files, stage a temporary probe
  and test it. Two matching failures are required for a new issue.
* The Fixer edits only previously read production lines. TEST checks syntax,
  protected paths, suspicious changes and duplicate diffs, applies the patch
  in a clean copy, checks exact bytes, and reruns the target and original suite.
  A failed verification rolls back the candidate and supplies feedback.
* The reviewer receives the evidence and verified diff in a fresh context.
  It must read each modified file before acceptance. It can rerun tests and
  reject a candidate but cannot change files. No PR is submitted.

The agent uses text actions with a constrained dispatcher in production.
The benchmark retains its original shell protocol. Model-written commands
are never passed to a host shell. Local replay exercises an incorrect fix,
a duplicate and a corrected candidate using a scripted provider and real Docker.
No live model was evaluated. The OpenMo HTTP 400 question remains open.
