# Step 4 | Python DEV canary and freeze

Two URL-only runs with OpenMo DeepSeek V4 Pro, thinking high. No intervention,
replacement, live rerun or PR submission. Both used daf7f16 plus the batch
budget guard included in this commit ($0.20 per repository and $0.30 total).
The parser change below was made after both live runs.

| Repository | Revision | Last stage | Requests | Tokens | Seconds | Billed USD |
| --- | --- | --- | ---: | ---: | ---: | ---: |
| tartley/colorama | 841634ed | reproduction failed | 24 | 33,811 | 211.2 | 0.006675577 |
| tkrajina/gpxpy | f8a8a9c9 | verified | 28 | 66,317 | 257.3 | 0.008391106 |

Both environments passed two baseline runs. One of two repositories
reached reproduction, patch, target pass, suite pass and review acceptance.
This DEV result is not an unseen evaluation of the frozen revision.

Colorama exhausted three eight-turn issue investigations. The dispatcher
rejected 19 actions, including structured tool calls and oversized reads.
No failing probe was established. This does not prove the issues are invalid.

For GPXPy issue 325, the generated test reproduced the stationary interval
error twice. The agent distinguished zero speed from missing data. The new
test and all 157 original tests passed, including the reviewer's rerun.
Review used a separate context on the same model. Maintainers have not
evaluated the local candidate.

Provider cumulative actual_cost increased by $0.0150666824. The final balance
was $1.50639932. The HTTP 400 failure did not recur in these two runs.

## Post-run general corrections

Accept a single XML or DSML action through the existing permission checks.
Paginate long reads and only authorize edits to displayed lines. Replaying
the 52 saved outputs through the dispatcher with simulated TEST callbacks
reduced rejections from 32 to 2. A multi-command reply and a malformed edit
remained rejected. This measures parsing, not additional repairs.

Offline suite with Docker enabled: 294 tests and 2 subtests passed.
Freeze tag: step4-python-freeze-v1. No Step 5 runs.
