# heldfixed-loop

Let a coding agent improve the harness of your LLM agent, and keep only the changes that help on
tasks it cannot see.

A harness is the code around a model: its prompts, tools and control flow. In each step an
improver, usually a coding agent, edits a copy of the harness.
[heldfixed](https://github.com/slavadubrov/heldfixed) runs the copy on hidden tasks with the same
model, and a fixed rule keeps the change or drops it. It is for engineers who have an agent and
tasks with checks, and who want a program to write and test the fixes. The article
[Closing the loop](https://slavadubrov.com/blog/2026/11/26/closing-the-loop-agent-harness/)
explains the method.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/slavadubrov/heldfixed-loop/main/docs/diagrams/one-kept-change.dark.svg">
  <img alt="Asked how many orders are pending, the starting harness makes one model call, searches for the status 'pending' and finds 0 orders, because no order has that status. The harness that the loop kept reads the stored values, asks the model which one is meant, searches for 'pending_payment' and finds 22, the right answer. On 36 questions that the improver never saw, the start passes 63 of 108 runs and the kept harness 97." src="https://raw.githubusercontent.com/slavadubrov/heldfixed-loop/main/docs/diagrams/one-kept-change.svg" width="840">
</picture>

## Read a finished campaign

This repository holds six campaigns with every run. You need
[uv](https://docs.astral.sh/uv/) and no API key:

```bash
git clone https://github.com/slavadubrov/heldfixed-loop
cd heldfixed-loop
uv run heldfixed-loop show examples/sql_desk/campaigns/run-1
```

It prints one line for each candidate: the decision, the success on the validation tasks, and the
start of the improver's note.

```text
000  start            val 0.77
001  screened on dev  val   -   The harness now uses bounded, read-only queries to discover ...
002  adopted          val 0.98  Added a post-draft check for text literals in SQL comparisons ...
```

Put `002` at the end of the command to read that change: the reason for the decision, the whole
note and the diff. The file
[`REPORT.md`](https://github.com/slavadubrov/heldfixed-loop/blob/main/examples/sql_desk/campaigns/run-1/REPORT.md) of the campaign has all
its numbers.

## How a campaign runs

You split your tasks into three sets. The improver reads the development runs, the validation runs
decide which changes stay, and the test runs measure the result at the end.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/slavadubrov/heldfixed-loop/main/docs/diagrams/six-minutes.dark.svg">
  <img alt="Campaign run-1 on a time scale of six minutes. The start passes 49 of 72 development runs and 83 of 108 validation runs, twice. The improver writes candidate 001, which passes 0 of 72 development runs and is dropped before validation. Candidate 002 passes 72 of 72, then 106 of 108 validation runs, and is kept. The loop stops, because no development question fails. On the test questions the start passes 63 of 108 runs and candidate 002 passes 97." src="https://raw.githubusercontent.com/slavadubrov/heldfixed-loop/main/docs/diagrams/six-minutes.svg" width="840">
</picture>

Candidate 001 looked for the stored values with `pragma_table_info`. The database of the example
refuses that call and counts it as an attempt to write, so all 72 runs failed. Candidate 002 used an
allowed query.

The figure does not show these rules:

- A candidate that changes nothing, repeats an earlier one or fails your own check is dropped
  without a run.
- A change stays only if it passes more validation runs than chance explains, and breaks no task.
- The loop also stops after 8 candidates, after 3 in a row that were not kept, or at your spending
  limit. All three numbers are options.
- An interrupted campaign continues when you give the same command again.

## Use it on your harness

```bash
pip install heldfixed-loop    # or: uv add heldfixed-loop
```

It needs Python 3.12 or later. Its only dependency is `heldfixed`, which has none.

Give the tasks of a
[use case](https://github.com/slavadubrov/heldfixed#evaluate-your-own-harness) the splits `dev`,
`val` and `test`, and put the harness in a folder of its own. Describe both in `my_target.py`:

```python
import json
import subprocess
import sys
from pathlib import Path

from heldfixed import Episode

from heldfixed_loop import Target
from my_tasks import USECASE  # your tasks, each with split="dev", "val" or "test"


def adapter(harness: Path):
    """The function that runs the harness in this folder on a list of tasks."""

    def run_tasks(tasks, trial):
        for task in tasks:
            command = [sys.executable, "agent.py", task.input]
            done = subprocess.run(command, cwd=harness, capture_output=True, text=True)
            if done.returncode:  # a failed run
                yield Episode(task.id, error=f"exit code {done.returncode}: {done.stderr}")
            else:  # agent.py prints {"reply": "...", "cost_usd": 0.01}
                answer = json.loads(done.stdout)
                yield Episode(task.id, reply=answer["reply"], cost_usd=answer["cost_usd"])

    return run_tasks


TARGET = Target(
    usecase=USECASE,
    seed=Path("my_harness"),  # the harness to start from
    adapter=adapter,
    frozen={"model": "provider/model-id"},  # what must not change
    brief="What the harness is for, and the limits that a change must respect.",
)
```

The guide says
[what an adapter returns](https://github.com/slavadubrov/heldfixed-loop/blob/main/docs/guide.md#what-the-adapter-returns)
when the provider fails.

You pay for the runs of your harness and for the improver. The default improver is an agent on the
OpenAI API and needs `OPENAI_API_KEY`. `--backend claude` starts Claude Code instead, and
`--improver` any command. Start a campaign, and read what it did:

```bash
heldfixed-loop run my_target:TARGET runs/first --backend claude --max-usd 20
heldfixed-loop show runs/first            # the ledger, one line per candidate
heldfixed-loop show runs/first 003        # one candidate: the decision, the note, the diff
heldfixed-loop report my_target:TARGET runs/first    # REPORT.md again, from the saved runs
```

The limit in dollars is checked before each step, so the last step and the test runs can go over it.

The same from Python:

```python
from heldfixed_loop import campaign, claude_code

result = campaign(TARGET, claude_code("sonnet", budget_usd=2.0), "runs/first", max_usd=20.0)
print(result["stopped"], result["final"])
if result["finished"]:  # an outage or a failed improver stops it before the test tasks
    print(result["test"]["000"]["success"], result["test"][result["final"]]["success"])
```

## What the saved campaigns show

The harness in
[`examples/sql_desk`](https://github.com/slavadubrov/heldfixed-loop/tree/main/examples/sql_desk)
answers questions about a shop's data with SQL. Its page explains each campaign, and how to run one
yourself for about $1.

| Campaign | Candidates | Kept | On the test tasks, from start to end |
| --- | --- | --- | --- |
| `run-1` | 2 | 1 | success 0.58 to 0.90 |
| `run-2` | 1 | 1 | success 0.58 to 1.00 |
| `no-feedback-1`, `no-feedback-2`: the improver sees no results | 3 each | 0 | success stays at 0.58 |
| `cost-1`: lower the cost | 8 | 7 | $0.00186 to $0.00137 per question, success stays at 1.00; 36 questions are too few to rule out a loss |
| `latency-1`: lower the latency | 3 | 0 | no change |

## Limits

- A small gain needs many validation runs. In a simulation with 36 validation tasks and 3 runs each,
  the loop kept 25% of the useful changes and none of the harmful ones. With 100 tasks and 5 runs it
  kept 57%.
- The validation score of the last harness is too high, because it was chosen by that score. Read
  its test score.
- The code of a candidate runs with your permissions. Use a container if you do not trust it.

## Documentation

- [Guide](https://github.com/slavadubrov/heldfixed-loop/blob/main/docs/guide.md): targets, improvers, decisions, costs, files
- [SQL desk](https://github.com/slavadubrov/heldfixed-loop/blob/main/examples/sql_desk/README.md): what the campaigns show
- [Changelog](https://github.com/slavadubrov/heldfixed-loop/blob/main/CHANGELOG.md): the library was `harness-loop` before 0.5
- [Contributing](https://github.com/slavadubrov/heldfixed-loop/blob/main/CONTRIBUTING.md): the setup and `make check`

MIT licence.
