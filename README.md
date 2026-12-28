# heldfixed-loop

![A candidate is tested against the current harness before the decision is recorded.](https://raw.githubusercontent.com/slavadubrov/heldfixed-loop/main/docs/workflow.svg)

Improve an agent harness in a closed loop, with the model held fixed.

A harness is the code around a model: its prompts, tools and control flow. In each step an
improver, usually a coding agent, edits a copy of the harness.
[heldfixed](https://github.com/slavadubrov/heldfixed) runs the copy on tasks that the improver
cannot see. A rule keeps the change or drops it, and a ledger records every candidate.

- The improver reads what failed on the development tasks. The validation tasks decide whether
  a change stays. The test tasks are scored once, at the end.
- A change stays only if its gain is larger than the difference between repeated runs, and only
  if it breaks no task.
- The improver can be Claude Code, a small agent on the OpenAI API, any command, or your own
  function.
- An interrupted campaign continues where it stopped. A report is rebuilt from the saved runs
  without calling a model.

## Install

```bash
pip install heldfixed-loop    # or: uv add heldfixed-loop
```

It needs Python 3.12 or later. Its only dependency is `heldfixed`, which has none.

## Use it

Give the tasks of a [use case](https://github.com/slavadubrov/heldfixed#use-it) the splits `dev`,
`val` and `test`, and put the harness in a folder of its own. Describe both in `my_target.py`:

```python
import json
import subprocess
import sys
from pathlib import Path

from heldfixed import Episode

from heldfixed_loop import Target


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
when the provider fails. Then start a campaign, and read what it did:

```bash
heldfixed-loop run my_target:TARGET runs/first --backend claude --max-usd 20
heldfixed-loop show runs/first            # the ledger, one line per candidate
heldfixed-loop show runs/first 003        # one candidate: the decision, the note, the diff
heldfixed-loop report my_target:TARGET runs/first    # REPORT.md again, from the saved runs
```

The same from Python:

```python
from heldfixed_loop import campaign, claude_code

result = campaign(TARGET, claude_code("sonnet", budget_usd=2.0), "runs/first", max_usd=20.0)
print(result["stopped"], result["final"])
if result["finished"]:  # an outage or a failed improver stops it before the test tasks
    print(result["test"]["000"]["success"], result["test"][result["final"]]["success"])
```

## One step

1. The improver gets a folder with a copy of the harness, the development tasks that fail, and
   the notes and decisions of earlier candidates. It edits the copy and writes a note.
2. A candidate that changes nothing, repeats an earlier one, or fails your own check is dropped
   without a run.
3. The candidate runs on the development tasks. If it does not pass more runs than the current
   harness, it is dropped.
4. The candidate runs on the validation tasks, and `heldfixed` compares it with the current
   harness. If the change is kept, the next step starts from it.

The loop stops after a number of candidates, after several in a row that were not kept, at a
spending limit, or when no development task fails. Then the first and the last harness run on
the test tasks, and `heldfixed` decides whether the gain also holds on other tasks.

## An example with saved runs

The harness in
[`examples/sql_desk`](https://github.com/slavadubrov/heldfixed-loop/tree/main/examples/sql_desk)
answers questions about a shop's data with SQL. Six campaigns are saved with every run, so you
can read them and rebuild their reports without an API key.

| Campaign | Candidates | Kept | On the test tasks, from start to end |
| --- | --- | --- | --- |
| `run-1` | 2 | 1 | success 0.58 to 0.90 |
| `run-2` | 1 | 1 | success 0.58 to 1.00 |
| `no-feedback-1`, `no-feedback-2`: the improver sees no results | 3 each | 0 | success stays at 0.58 |
| `cost-1`: lower the cost | 8 | 7 | $0.00186 to $0.00137 per question, success stays at 1.00; 36 questions are too few to rule out a loss |
| `latency-1`: lower the latency | 3 | 0 | no change |

## Documentation

- [Guide](https://github.com/slavadubrov/heldfixed-loop/blob/main/docs/guide.md): the target,
  improvers, decisions and how often they are right, objectives, costs, files, limits
- [SQL desk](https://github.com/slavadubrov/heldfixed-loop/blob/main/examples/sql_desk/README.md):
  the example and what its campaigns show
- [Changelog](https://github.com/slavadubrov/heldfixed-loop/blob/main/CHANGELOG.md): this
  library was called `harness-loop` before 0.5

`heldfixed-loop` is the companion library of Part 5 of the
[Recursive Harness Engineering](https://slavadubrov.com/blog/) articles.

MIT licence.
