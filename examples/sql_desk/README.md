# SQL desk: an example with six saved campaigns

The harness answers a question about a shop's data with one SQL query. The evaluator runs the
query on its own copy of the database and compares the rows with those of a reference query. The
fixed model is OpenAI `gpt-6.2-sol` with `reasoning_effort="low"`.

| File | What it is |
| --- | --- |
| `seed/desk.py` | The starting harness: a prompt with the schema, and one model call |
| `shop.py` | The environment: a SQLite database from a fixed seed, read-only access, the model client |
| `tasks.py` | 96 questions with reference queries: 24 `dev`, 36 `val`, 36 `test` |
| `target.py` | The use case, the adapter, the check of a candidate, and the `Target` |
| `runner.py` | Runs a harness on questions, in a process of its own |
| `reference/` | What the improver may read about `db` and `model` |
| `campaigns/` | Six campaigns with every run, their ledgers and their reports |

## Read the saved campaigns

This needs [uv](https://docs.astral.sh/uv/) and no API key:

```bash
git clone https://github.com/slavadubrov/heldfixed-loop
cd heldfixed-loop
uv run heldfixed-loop show examples/sql_desk/campaigns/run-1
uv run heldfixed-loop show examples/sql_desk/campaigns/run-1 002
uv run heldfixed-loop report examples.sql_desk.target:TARGET examples/sql_desk/campaigns/run-1
```

| Campaign | Candidates | Kept | Test success, from start to end | Questions |
| --- | --- | --- | --- | --- |
| [`run-1`](campaigns/run-1/REPORT.md) | 2 | 1 | 0.58 to 0.90 | 13 better, 0 worse |
| [`run-2`](campaigns/run-2/REPORT.md) | 1 | 1 | 0.58 to 1.00 | 15 better, 0 worse |
| [`no-feedback-1`](campaigns/no-feedback-1/REPORT.md) | 3 | 0 | 0.58 | |
| [`no-feedback-2`](campaigns/no-feedback-2/REPORT.md) | 3 | 0 | 0.58 | |

The database stores values such as `pending_payment` and `NLD`. A query that asks for `pending` or
`Netherlands` runs, and returns the wrong rows. All four campaigns proposed on their first attempt
to look up the stored values:

- In `run-1` and in both campaigns without feedback, the first candidate used SQLite's
  `pragma_table_info` to find the text columns. The read-only database refuses it and records a
  violation. All 72 development runs failed, so these candidates never reached validation.
- In `run-1`, the improver saw that the development score fell, and which questions the current
  harness failed. Its next candidate checked the text values after the first draft, and asked the
  model to repair only the missing ones. It was kept.
- In `run-2`, the first candidate read the stored values with an allowed `SELECT` before the draft.
  It was kept too. Both kept changes improved 9 of the 36 validation questions and made none worse.
- Without feedback, the improver saw its own notes and an unchanged harness. It went on to advice in
  the prompt and to syntax checks, and none of that was kept.

These are four campaigns on one invented database.

## Lower cost and latency

Two more campaigns start from the harness that `run-2` kept. Both used `--frontier`.

| Campaign | Candidates | Kept | On the test questions, from start to end |
| --- | --- | --- | --- |
| [`cost-1`](campaigns/cost-1/REPORT.md) | 8 | 7 | $0.00186 to $0.00137 per question, 650 to 447 tokens; success stays at 1.00 |
| [`latency-1`](campaigns/latency-1/REPORT.md) | 3 | 0 | No candidate's p95 latency interval was below zero |

In `cost-1` every kept change makes the prompt shorter: a shorter instruction, a compact schema,
shorter hints about the stored values. On the test questions the last harness is cheaper, and both
harnesses passed every run. The decision is still inconclusive: 36 questions without a failure
cannot rule out a success loss of 0.076 on others, and the margin of the use case is 0.02.

In `latency-1` two runs of the starting harness differed by 0.31 seconds in p95 latency, and no
candidate differed from it by more than 0.19.

Across all six campaigns, three harnesses are on the frontier:

```bash
uv run heldfixed-loop frontier examples.sql_desk.target:TARGET examples/sql_desk/campaigns/*
```

| Harness | Success | $ per task | p95 latency, s |
| --- | --- | --- | --- |
| `cost-1/008` | 1.00 | $0.00137 | 3.22 |
| `latency-1/001`, not kept by the rule | 1.00 | $0.00177 | 2.78 |
| `no-feedback-1/000`, the start | 0.58 | $0.00130 | 2.93 |

The four campaigns above have the same starting harness, so the command lists it once. A latency
that is 0.44 seconds lower puts `latency-1/001` on the frontier. That may be chance: in these
campaigns the p95 latency of one harness changed by up to 0.25 seconds from one run on the test
questions to another, and by up to 0.54 seconds on the validation questions.

## Run a new campaign

```bash
export OPENAI_API_KEY=...
uv run heldfixed-loop run examples.sql_desk.target:TARGET runs/mine --trials dev=3,val=3,test=3
uv run heldfixed-loop run examples.sql_desk.target:TARGET runs/blind --trials dev=3,val=3,test=3 --no-feedback
```

Each of the four campaigns on success cost about $1, of which the improver used $0.08 to $0.16.
`SQL_DESK_MODEL` and `SQL_DESK_REASONING_EFFORT` choose another model for the harness.
