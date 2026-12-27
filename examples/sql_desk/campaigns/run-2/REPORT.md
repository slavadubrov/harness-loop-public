# Campaign on sql-desk

- Saved use case: `sql-desk` v3. Regraded with `sql-desk` v3.
- Model held fixed: `gpt-6.2-sol`
- Runs per task: 3 on development, 3 on validation, 3 on test
- Adoption rule: one step of a loop, intervals at 95.00%
- The campaign proposed 1 candidates and adopted 1. Regrading supports 1 on the recorded path.
- Improver: $0.08 in 0.9 minutes.
- Evaluation: $1.0179 in 3.7 minutes, for 360 runs of candidates, 108 of the noise check and 216 on the test tasks.
- Recorded stop: no development task fails
- Noise check, two runs of the starting harness: success +0.01 (-0.01 to +0.03). The runs do not differ by more than chance.
- With intervals at 95.00%, sensitivity check across 1 candidates: the same decisions

## Every candidate

Development screens and validation decisions are recomputed from saved runs. A decision without grading evidence is marked as recorded only. Test scores describe the harnesses the campaign actually tested.

| Candidate | Change to | Development success | Validation success | Difference on validation | Decision | Why |
|---|---|---|---|---|---|---|
| 000 |  | 0.67 | 0.77 (0.61 to 0.90) |  | start | the starting harness |
| 001 | 000 | 1.00 | 1.00 (0.92 to 1.00) | +0.23 (+0.09 to +0.37) | adopted | success is higher by +0.231 (interval +0.089 to +0.374): 9 tasks better, 0 worse, p < 0.001 |

## What each candidate changed

**001** (adopted). The harness now uses a single read-only probe to find small sets of stored text values and adds them to the SQL prompt. This should fix failures where the model guessed order statuses, country names, or product categories instead of using the database’s actual codes, including in cancellation rates and non-cancelled order counts. The harness still makes one model call and falls back to the schema alone if the probe fails.
Files: `desk.py` (+78 -3). Diff: `candidates/001/patch.diff`.

## Test tasks, scored once

| Harness | Success | pass^k | Violations | $ per task | $ per success | p50 latency, s | p95 latency, s | Calls per task | Tokens per task | Infra errors | Undecided | valid sql |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 000 | 0.583 (0.414 to 0.743) | 0.583 (0.414 to 0.743), k=3 | 0 | 0.00130 (0.00115 to 0.00144) | 0.00222 (0.00164 to 0.00330) | 1.60 (1.51 to 1.76) | 2.87 (2.19 to 3.17) | 1.00 (1.00 to 1.00) | 414 (397 to 431) | 0 | 0 | 1.000 (1.000 to 1.000) |
| 001 | 1.000 (0.920 to 1.000) | 1.000 (0.920 to 1.000), k=3 | 0 | 0.00187 (0.00169 to 0.00204) | 0.00187 (0.00171 to 0.00205) | 1.68 (1.57 to 1.87) | 3.29 (2.40 to 3.51) | 1.00 (1.00 to 1.00) | 650 (630 to 670) | 0 | 0 | 1.000 (1.000 to 1.000) |

| Tag | Tasks | 000 | 001 |
|---|---|---|---|
| easy | 12 | 0.833 (0.540 to 1.000) | 1.000 (0.774 to 1.000) |
| medium | 12 | 0.500 (0.200 to 0.800) | 1.000 (0.774 to 1.000) |
| hard | 12 | 0.417 (0.132 to 0.725) | 1.000 (0.774 to 1.000) |

**001** against **000** on 36 tasks: **adopt**

- the base misses the bar: success = 0.5833, needs >= 0.8

| Metric | Candidate minus base | Interval |
|---|---|---|
| success | +0.417 | +0.247 to +0.586 |
| cost_per_task | +0.00057 | +0.00052 to +0.00062 |
| latency_p50 | +0.08 | -0.02 to +0.20 |
| latency_p95 | +0.42 | -0.06 to +0.64 |
| calls_per_task | +0.00 | +0.00 to +0.00 |
| tokens_per_task | +236 | +231 to +241 |
| valid sql | +0.000 | +0.000 to +0.000 |

Better on 15 tasks, worse on 0. Intervals are at 95%.
