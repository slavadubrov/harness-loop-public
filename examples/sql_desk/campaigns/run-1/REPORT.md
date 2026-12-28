# Campaign on sql-desk

- Saved use case: `sql-desk` v3. Regraded with `sql-desk` v3.
- Model held fixed: `gpt-6.2-sol`
- Runs per task: 3 on development, 3 on validation, 3 on test
- Adoption rule: one step of a loop, intervals at 95.00%
- The campaign proposed 2 candidates and adopted 1. Regrading supports 1 on the recorded path.
- Improver: $0.16 in 1.9 minutes.
- Evaluation: $0.9990 in 4.2 minutes, for 432 runs of candidates, 108 of the noise check and 216 on the test tasks.
- Recorded stop: no development task fails
- Noise check, two runs of the starting harness: success +0.00 (+0.00 to +0.00). The runs do not differ by more than chance.
- With intervals at 97.50%, sensitivity check across 2 candidates: the same decisions

## Every candidate

Development screens and validation decisions are recomputed from saved runs. A decision without grading evidence is marked as recorded only. Test scores describe the harnesses the campaign actually tested.

| Candidate | Change to | Development success | Validation success | Difference on validation | Decision | Why |
|---|---|---|---|---|---|---|
| 000 |  | 0.68 | 0.77 (0.61 to 0.90) |  | start | the starting harness |
| 001 | 000 | 0.00 | not run |  | screened on dev | development success 0.00 is not above the base's 0.68 |
| 002 | 000 | 1.00 | 0.98 (0.89 to 1.00) | +0.21 (+0.08 to +0.35) | adopted | success is higher by +0.213 (interval +0.078 to +0.348): 9 tasks better, 0 worse, p < 0.001 |

## What each candidate changed

**001** (screened on dev). The harness now uses bounded, read-only queries to discover the exact labels stored in low-cardinality text columns and includes them in the existing model prompt. This targets the observed failures where otherwise valid SQL used guessed order statuses, country names, or product categories instead of the database’s stored codes. It still makes one model call per question and falls back to the schema alone if it cannot discover any labels.
Files: `desk.py` (+75 -3). Diff: `candidates/001/patch.diff`.

**002** (adopted). Added a post-draft check for text literals in SQL comparisons. The harness uses bounded, read-only lookups to check the specific columns used by the draft and asks the model to map missing literals to exact stored values only when there is a clear match. It substitutes only those validated literals, leaving the rest of the SQL unchanged. This targets the status, country, and category mismatches in the development feedback, including wrong counts from negated status filters.
Files: `desk.py` (+96 -2). Diff: `candidates/002/patch.diff`.

## Test tasks, scored once

| Harness | Success | pass^k | Violations | $ per task | $ per success | p50 latency, s | p95 latency, s | Calls per task | Tokens per task | Infra errors | Undecided | valid sql |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 000 | 0.583 (0.414 to 0.743) | 0.583 (0.414 to 0.743), k=3 | 0 | 0.00130 (0.00115 to 0.00145) | 0.00223 (0.00164 to 0.00333) | 1.64 (1.50 to 1.78) | 3.04 (2.14 to 3.46) | 1.00 (1.00 to 1.00) | 414 (396 to 431) | 0 | 0 | 1.000 (1.000 to 1.000) |
| 002 | 0.898 (0.777 to 0.977) | 0.861 (0.721 to 0.964), k=3 | 0 | 0.00151 (0.00128 to 0.00175) | 0.00169 (0.00141 to 0.00201) | 1.65 (1.47 to 2.29) | 3.94 (2.98 to 4.45) | 1.34 (1.19 to 1.50) | 506 (448 to 563) | 0 | 0 | 1.000 (1.000 to 1.000) |

| Tag | Tasks | 000 | 002 |
|---|---|---|---|
| easy | 12 | 0.833 (0.540 to 1.000) | 0.917 (0.647 to 1.000) |
| medium | 12 | 0.500 (0.200 to 0.800) | 0.917 (0.677 to 1.000) |
| hard | 12 | 0.417 (0.132 to 0.725) | 0.861 (0.587 to 1.000) |

**002** against **000** on 36 tasks: **adopt**

- the base misses the bar: success = 0.5833, needs >= 0.8

| Metric | Candidate minus base | Interval |
|---|---|---|
| success | +0.315 | +0.162 to +0.467 |
| cost_per_task | +0.00021 | +0.00011 to +0.00032 |
| latency_p50 | +0.01 | -0.10 to +0.45 |
| latency_p95 | +0.90 | +0.76 to +1.46 |
| calls_per_task | +0.34 | +0.19 to +0.50 |
| tokens_per_task | +92 | +48 to +136 |
| valid sql | +0.000 | +0.000 to +0.000 |

Better on 13 tasks, worse on 0. Intervals are at 95%.
