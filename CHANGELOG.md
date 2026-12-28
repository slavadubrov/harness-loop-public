# Changelog

The version follows [semantic versioning](https://semver.org). Before 1.0, a minor version may
change the interface.

## 0.5.0 (2026-12-28)

`harness-loop` is now `heldfixed-loop`, because another project has the name `harnessloop` on PyPI.
It uses [`heldfixed`](https://github.com/slavadubrov/heldfixed), the successor of `harness-evals`.

| `harness-loop` 0.4 | `heldfixed-loop` 0.5 |
| --- | --- |
| `import harness_loop` | `import heldfixed_loop` |
| `harness-loop run ...` | `heldfixed-loop run ...` |
| `harness-loop show - FOLDER` | `heldfixed-loop show FOLDER` |
| `from harness_evals import ...` in a target | `from heldfixed import ...`; see its [changelog](https://github.com/slavadubrov/heldfixed/blob/main/CHANGELOG.md) |

Reports of campaigns that `harness-loop` saved can still be rebuilt. A campaign that it left
unfinished cannot be continued: finish it with the old version, or start a new one.

Changed:

- The decision on the test tasks uses the normal rule of `heldfixed.compare`, and no longer the
  rule of a step. A step asks whether a change helps on the validation tasks. Here the question is
  whether the last harness is better on other tasks too. The campaign `cost-1` was recorded as
  `adopt`, and its report now says `inconclusive`.
- A run that the provider broke is repeated after 10 seconds, 1 minute and 10 minutes. Then the
  campaign stops, and the same call continues it. Before, such a run counted as failed after one
  more try at once, so an outage could end a campaign and use up its test tasks. When an adapter
  cannot tell an outage from a harness that fails, the starting harness shows it.
- With a latency objective, the current harness runs next to each candidate on the development tasks
  too, and not only on the validation tasks.
- `max_usd` is refused when no run reports its cost. Before, such runs counted as free.
- An improver that reaches its spending limit, its time limit or its number of steps has failed, and
  its unfinished change is not scored.
- `campaign` checks more before it spends anything: its settings, the target, the program or the
  key of the improver, and the tasks. It refuses tasks that would make its result wrong, such as one
  input in two splits, and fewer than 6 independent validation tasks, on which no change can be
  kept.

Fixed:

- Files that a harness wrote while it ran, such as a log, stayed in its folder. The next improver
  could read validation inputs there. Now every trial gets a new copy of the harness, outside the
  folder of the campaign.
- The noise check stopped campaigns in which nothing was wrong: 8% of them with 36 validation tasks
  and 5 runs, and 26% with 100 tasks and 3 runs. It also missed large differences when a gate, a
  guardrail or one task spoke against the better run. It now compares the passed runs of all tasks,
  and chance alone stops at most about 1 campaign in 200.
- A candidate that does not load, that calls `sys.exit()`, or whose reply is not text could stop a
  campaign for good. It now fails its runs, and the campaign goes on.
- After an interruption, `scripted` started again with its first step, and a campaign with Claude
  Code did not continue after an update of Claude Code.
- A proposal that could not be saved, for example because the improver had deleted `harness/`, was
  lost, and its cost was not counted.
- With `"verbose": true` in the settings of Claude Code, its proposals were paid for and then lost.
- A frontier over several campaigns dropped harnesses when two folders had the same name, and with
  `--split val` it marked harnesses that miss a gate.
- The README called `openai_agent(step_budget_usd=...)`. The argument is `budget_usd`. The code and
  the commands in the documents are tests now.
- `--improver "my-agent 'two words'"` split the quoted argument.
- A file tool call that could not work, such as writing to a folder, stopped the campaign. The agent
  now gets the error and can correct it.
- Saving a file of a campaign overwrote a file next to it that had the same name plus `.tmp`.
- `--level 95` or a negative `--max-usd` was accepted. Such a campaign failed only after it had paid
  for the first runs.

New:

- An interrupted split continues with the tasks that are missing.
- `trajectory.svg` shows the metric that the campaign improves. Before, a campaign that lowered cost
  got a flat line of success.
- The result says whether the campaign `finished`, and `heldfixed-loop run` exits with 1 if it did
  not.
- Errors of the command line are one line. `--version` exists.
- `docs/simulate.py` measures how often a campaign keeps useful, useless and harmful changes.
- Types are checked with Pyrefly, and the package ships them.

## 0.4.1 and earlier

See the [history of `harness-loop`](https://github.com/slavadubrov/heldfixed-loop/commits/main).
