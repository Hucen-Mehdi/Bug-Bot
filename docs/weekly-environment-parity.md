# Weekly note — Simple Loop environment parity

The previous **10/30** and **11/30** results were measured **with an environment bug**. The agent worked in `/work` while Python searched `/workspace/src:/workspace`. Packaging loaded an installed version and Jinja failed to import. Independent scoring used the intended source, so verified passes still count. The aggregate solve rates need remeasurement.

At `65294bf`, the agent, DONE check and scorer use the same workspace, Python path and image within each run. The preflight compares failing pytest names to the recorded baseline before contacting the model. All 10 Python dev tasks matched offline. Six unit tests passed.

Two targeted runs used `nvidia/nemotron-3.5-super-vl-120b-a12b` with a 40-step limit, 400,000-token guard and 900-second deadline.

| Task | Prior runs in each experiment | New result | Steps | HTTP requests | Tokens | Elapsed | Rate-limit waits |
|---|---|---|---:|---:|---:|---:|---:|
| Packaging | 0/3 | Verified, 240 passed | 16 | 19 | ~83,535 | 364.61 s | 180 s |
| Jinja | 0/3 | Step limit, no patch | 40 | 51 | 230,527 | 834.02 s | 660 s |

Packaging started with two failures and 238 passes. The model edited only `src/packaging/tags.py`. A fresh scoring container passed the unchanged task tests. Usage records cover 70,336 tokens. The estimate includes a reserve for one read timeout. Jinja reproduced one failure with 53 passes. The model investigated the compiler through step 40 without changing source, so no patch was scored. HTTP 429 responses consumed no token budget.

These two selected tasks cannot establish a new overall solve rate. No holdout tasks or paid APIs were used.
