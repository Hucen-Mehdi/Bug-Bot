# M5 frozen Python evaluation

Both batches used 3ab6f79 with OpenMo DeepSeek V4 Pro, high thinking. Tag m5-python-freeze-v1 was created after DEV. No code changes, manual fixes, submissions or operator reruns. Each URL was given one invocation. Internal recovery was enabled. Unseen means no prior match found in the local evaluation records checked. Selection used a fixed candidate pool, not a random sample of GitHub.

| Stage | DEV | Frozen |
|---|---:|---:|
| Attempted | 6 | 12 |
| Checked out | 6 | 11 |
| Deterministic environment passed | 6 | 6 |
| Agent recovered / attempted | 0/0 | 0/5 |
| Issue chosen | 6 | 6 |
| Reproduced | 0 | 0 |
| Patch | 0 | 0 |
| Target passed | 0 | 0 |
| Suite passed after repair | 0 | 0 |
| Review passed | 0 | 0 |
| Human audit | No candidates | No candidates |

All three frozen targets missed (8 environments, 4 reproductions, 2 verified repairs). Count every failure. No model-quality comparison is possible from this run.

DEV used equal $0.041666666 ceilings within $0.25. All six first calls returned HTTP 502, then conservative reservations blocked another call. DEV took 2,157.3 seconds with zero reported tokens and $0 billed.

Frozen used $0.10 per repo and $0.90 total. 3,924.9 seconds summed, 264.95 seconds median. 59,070 reported tokens, $0.024161491 billed by account usage delta. Per-row billing may lag. Zero reported tokens on errors means no usage received. Reservations are not charges.

First failures were one clone, one import, three test collections, one install, four reproduction-stage HTTP 502 cases, one reproduction cost guard (pytest-xdist, 1,609 affordable output tokens versus 2,048 minimum), and two truncated replies on the final repo (Trio, one failed attempt). The five environment agent sessions also received HTTP 502. Of 31 frozen requests, 18 returned HTTP 502 and 13 returned HTTP 200. No fix was produced.

See results.csv for attempts, rule.txt and pool.txt for selection, excluded.json and screen.json for matching and screening, and urls.txt for frozen order. Local raw run folders are production-50e186209e and production-439c4e3d8a under logs.
