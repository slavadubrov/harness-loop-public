# Guide

## The target

A `Target` says what the loop improves and how to score it.

| Field | What it is |
| --- | --- |
| `usecase` | A `heldfixed.UseCase` whose tasks have the splits `dev`, `val` and `test` |
| `seed` | The folder of the harness to start from |
| `adapter` | A function that takes a harness folder and returns the adapter that runs it |
| `frozen` | What must not change: at least the model |
| `brief` | What the harness is for and which limits a change must respect; the improver reads it |
| `reference` | A folder that the improver may read, such as API notes or a policy |
| `validate` | A function that takes a harness folder and returns its problems before any run |

Use `validate` to reject a candidate that changes what must stay fixed, or that copies a
development task into the harness:

```python
def validate(harness):
    code = "".join(path.read_text() for path in harness.rglob("*.py"))
    problems = []
    if "provider/model-id" not in code:
        problems.append("the model was changed")
    if copied := [task.id for task in USECASE.split("dev") if task.input in code]:
        problems.append(f"it copies development tasks: {', '.join(copied)}")
    return problems
```

Before it spends anything, `campaign` checks its settings and the tasks. It refuses tasks that
would make the result wrong, such as one input in both `dev` and `test`, and fewer than 6
independent validation tasks. Run `heldfixed lint --usecase my_tasks` to see these errors and
weaker findings.

If a check needs a judge, call `heldfixed.judge` in the adapter, before it returns the episodes.
Its verdicts are then saved with the runs, and a report does not ask the judge again.

### What the adapter returns

| What happened | The episode |
| --- | --- |
| The run ended | `reply`, `cost_usd` and what else you measure |
| The harness failed: an exit code, an exception, no answer in time | `error="..."`: a failed run |
| The provider failed: no connection, HTTP 429 or 503 | `infra_error=True` and the `error`: the run is repeated |

An exception that leaves the adapter is a failed run too. Return `cost_usd` for every run, and 0.0
for a free one: `max_usd` and every rule on cost need it.

Decide about `infra_error` and `cost_usd` with something that the harness cannot change, such as a
gateway or the client that your adapter passes in. Otherwise an improver can write a harness that
calls its own failures an outage, or that reports no cost.

Every trial gets a new copy of the harness, in a temporary folder outside the campaign. The copy is
deleted afterwards, so no trial sees what another one wrote, and the improver does not see it
either. The tasks of one trial share the copy. If that matters, copy the folder again for every
task.

`trial` makes samples different. The campaign also uses numbers above the trials that you asked
for, so do not use it as an index.

Put a trace of the run in `Episode.extra`. The improver reads it, and it is often what shows why a
task failed.

## The improver

| Improver | What it is |
| --- | --- |
| `claude_code(model, budget_usd=1.5)` | Claude Code in its restricted mode: `--backend claude` |
| `openai_agent(model, reasoning_effort="medium", budget_usd=1.5)` | An agent on the OpenAI Responses API with five file tools: `--backend openai`, the default |
| `command(["my-agent", "--yes"])` | Any command. It starts in the workspace: `--improver "my-agent --yes"` |
| `scripted([step, step])` | Prepared changes, for tests or to score harnesses that you wrote yourself |

`budget_usd` and `timeout`, in seconds, limit one proposal. An improver that reaches a limit has
failed: the campaign stops, and its unfinished change is not scored. The first two can only read
and edit files in the workspace, and the ledger records every attempt to leave it.

A command runs with your permissions and its cost is unknown, so put it in a sandbox of your own.
The time limit ends the command, and not the programs that it started: let a shell script start
your agent with `exec`.

An improver is a function that takes the workspace and returns a `Proposal`. You can write one:

```python
from heldfixed_loop import Proposal


def my_improver(workspace):
    task = (workspace / "TASK.md").read_text()
    note = edit_with_my_agent(task, workspace / "harness")
    return Proposal(note=note, cost_usd=0.12)


my_improver.describe = {"model": "provider/model-id"}
```

The campaign records `describe`. A campaign that continues must have an improver with the same
value, so leave out what you may want to change, such as a spending limit.

### What the improver sees

It works in a temporary folder outside the campaign:

| In the workspace | What it is |
| --- | --- |
| `TASK.md` | Your brief and the rules of a step |
| `harness/` | A copy of the current harness; a change anywhere else is thrown away |
| `feedback/dev.md` | The development tasks that fail, the failed checks and example runs |
| `feedback/dev.jsonl` | Every development run in full |
| `history.md` | Earlier candidates: the note, the changed files, the decision and its reasons |
| `reference/` | Your reference material |

It gets no validation or test task, none of their runs, not the code of the checks, and not the
folder of the campaign.

## How a step is decided

First the candidate runs on the development tasks. A candidate that does not pass more runs than
the current harness is dropped, and no validation run is spent on it. `--no-screen` turns this
off.

Then `heldfixed.compare(..., step=True)` compares the validation runs of the candidate and the
current harness, in this order:

1. Reject the candidate if it misses a gate that the current harness clears, breaks a critical
   rule more often, or breaks a guardrail.
2. Reject it if it breaks a task: it passes the task less often, by more than repeated runs
   explain. With 3 runs, only a fall from 3 passed runs to 0 is enough.
3. Keep it if it passes more runs in total, by more than repeated runs explain.
4. Otherwise the answer is inconclusive, and the current harness stays.

The [decision rules](https://github.com/slavadubrov/heldfixed/blob/main/docs/decisions.md) of
heldfixed give the tests behind these words.

A campaign makes many decisions on the same validation tasks, and each kept change was chosen
because it did well there. So the validation score of the last harness is too high: read its test
score. The report also repeats every decision at a stricter level, as if the candidates shared one
error rate. `--level 0.99` makes the campaign itself stricter.

### The decision on the test tasks

A step asks whether a change helps on these validation tasks. Whether to replace the first harness
by the last one is a question about other tasks, so the normal rule of `heldfixed.compare` decides
it, without `step=True`. It asks for more: a gain must be too large for chance among tasks, and a
harness that is only cheaper must also show that it loses no more success than the margin of the
use case. With few test tasks the answer is often inconclusive, even after steps that were kept.

### The noise check

Before the first step, the starting harness runs on the validation tasks a second time. If it
passes more or fewer runs than the first time by more than chance, something other than the harness
changes the results: the environment keeps state between runs, or the provider changed the model.
The campaign then stops. Another objective, such as cost, must not differ either. In simulations,
chance alone stopped about 1 campaign in 1,000, and up to 1 in 200 with cost or latency as the
objective.

### How often it is right

[`simulate.py`](simulate.py) runs whole campaigns on invented tasks with known pass rates. Of the
proposed changes, 40% are useful: each removes one of six reasons why tasks fail. 30% change
nothing that matters, and 30% break 6% of the tasks.

| Validation tasks | Runs per task | Kept: useful | Kept: without effect | Kept: harmful | Success gained | Ends worse than it began |
|---|---|---|---|---|---|---|
| 36 | 3 | 24.7% | 0.6% | 0.0% | +0.04 | 0.0% |
| 36 | 5 | 32.9% | 0.4% | 0.0% | +0.06 | 0.0% |
| 36 | 10 | 47.4% | 0.6% | 0.0% | +0.08 | 0.0% |
| 100 | 3 | 43.0% | 0.8% | 0.0% | +0.07 | 0.0% |
| 100 | 5 | 56.8% | 0.6% | 0.0% | +0.09 | 0.0% |

The loop keeps almost no wrong change, and it drops many useful ones. Each useful change here
improves about 1 task in 15, so with 36 validation tasks it often reaches only one or two. What
helps is more validation runs in total: more tasks and more runs per task help about equally.

## Lower cost or latency

By default a step must raise success. With `objective="cost_per_task"`, or
`--objective cost_per_task`, it must lower that metric while success holds within the margin of
the use case. The other choices are `latency_p50`, `latency_p95`, `calls_per_task` and
`tokens_per_task`.

- The development runs must show a lower value and no lower success.
- A step is kept when the whole interval of the metric lies below 0.
- Latency depends on the load at the provider. With a latency objective, the current harness runs
  again next to each candidate, which doubles these runs.
- A campaign that lowers cost does not stop when no development task fails.

`--seed` starts from another folder than the target's, such as the harness that an earlier
campaign kept:

```bash
heldfixed-loop run my_target:TARGET runs/cheaper --objective cost_per_task --seed runs/first/candidates/003/harness
```

## Several good harnesses

A campaign ends with one harness. `frontier=True`, or `--frontier`, also scores the others that a
person may prefer. A harness is on the frontier when no other is at least as good on success, cost
per task and p95 latency, and better on one of them. Harnesses that miss a gate which the start of
their campaign clears, or that break more critical rules, are left out. The report gets a table and
two figures.

`heldfixed-loop frontier` does this for the saved runs of several campaigns:

```bash
heldfixed-loop frontier my_target:TARGET runs/first runs/cheaper --out runs/frontier
```

The frontier uses measured values, not intervals. Harnesses that are close may change places in
another sample.

## A control without feedback

`feedback=False`, or `--no-feedback`, shows the improver the harness, the brief, the reference
material and its earlier notes, but no result of any run. Candidates are scored and decided as
before. Compare such a campaign with a normal one to see what the feedback adds.

## Costs and interruptions

`max_usd` is checked before each proposal, so the last step can go over it. The runs on the test
tasks cost extra. A campaign in which no run reports its cost refuses `max_usd`.

The totals include the noise check, the test runs and failed proposals, and they count unknown costs
separately. They leave out runs that broke and were repeated, the runs that check whether the
provider works, and the step in progress when a campaign stops. The time of a set of runs includes
the pauses between its parts.

If a campaign is interrupted, call it again with the same arguments. Saved runs and proposals are
not repeated. The use case, the settings, the improver and the versions of both libraries must be
the same. Only `max_candidates`, `patience`, `max_usd`, `test` and the limits of the improver may
change, and the improver itself while there is no candidate. Only one process may write to a
campaign.

If the improver fails, for example at a spending limit, the campaign stops before the test tasks
are used. `result["finished"]` is then `False` and the command exits with 1. Run it again to
continue. After the test tasks are scored, a campaign never steps again, because they are no longer
new.

### Runs that break

A run with `infra_error=True` says nothing about the harness, so the campaign repeats it, after 10
seconds, 1 minute and 10 minutes. If it still breaks, the campaign stops, with `finished` False. The
same call continues it later. No other run is repeated.

An adapter cannot always tell who broke a run. The starting harness has ended tasks before, so the
campaign uses it to find out:

- **Runs failed.** The starting harness repeats three tasks. If it ends none of them, the provider
  is down, and the failed runs are repeated like broken ones. Otherwise they stay failed. An
  outage that is over by then is not seen: return `infra_error=True` for it.
- **The same runs broke twice.** The starting harness repeats their tasks. If it ends all of them,
  and these runs of the candidate break once more, the harness breaks them itself, for example with
  a prompt that is too long. They have failed.

The report says how many runs of each candidate broke and were repeated.

## What is on disk

```text
runs/first/
  campaign.json              what was held fixed: the model, the tasks, the settings
  ledger.jsonl               one line per candidate
  candidates/003/
    harness/                 the candidate's files
    patch.diff, NOTE.md      what changed, and why in the words of the improver
    seen/                    what the improver was shown
    dev/, val/               the runs, as heldfixed saves them
    dev-base/, val-base/     the current harness at the same time, for a latency objective
  candidates/000/val-again/  the second runs of the noise check
  noise.json                 the result of the noise check
  test/000/, test/003/       the first and the last harness on the test tasks
  result.json, REPORT.md, trajectory.svg, frontier-*.svg
```

`report` grades the saved runs again and takes every decision again. If your checks have changed
since, the report says where a decision differs from the ledger.

## Limits

- The code of a candidate runs with the permissions of your adapter. Run it in a container if you
  do not trust it.
- The validation runs of the current harness are used again for later candidates, so the two sides
  of a comparison may be hours apart. A latency objective avoids this.
- A small gain needs many validation runs, as the table above shows.
