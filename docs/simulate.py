"""How often does a campaign keep the right changes? This script makes the table in
docs/guide.md:

    uv run python docs/simulate.py

It runs whole campaigns on invented tasks. The chance that a harness passes a task is known,
so the script can count wrong decisions. Nothing calls a model. It uses half of the
processor's cores and needs about half a minute on 9 of them.
"""

from __future__ import annotations

import json
import random
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from os import cpu_count
from pathlib import Path
from statistics import fmean
from tempfile import TemporaryDirectory
from typing import Any

from heldfixed import Episode, Task, UseCase, state

from heldfixed_loop import Proposal, Target, campaign, read_ledger

CAMPAIGNS, CANDIDATES = 200, 8  # per row of the table
MODES = 6  # the tasks that fail do so for one of six reasons
KINDS = {"useful": 0.4, "without effect": 0.3, "harmful": 0.3}


def invent(rng: random.Random, split: str, n: int) -> list[Task]:
    """Most tasks nearly always pass, a quarter nearly never, the others half of the time."""
    tasks = []
    for i in range(n):
        chance = rng.choices([0.97, 0.5, 0.02], [0.6, 0.15, 0.25])[0]
        task: dict[str, Any] = {"n": i, "split": split, "chance": chance, "place": rng.random()}
        task["mode"] = rng.randrange(MODES) if chance < 0.9 else None
        tasks.append(Task(f"{split}-{i}", task, (state(),), split))
    return tasks


def chance(task: Task, harness: dict) -> float:
    """The true chance that the harness passes the task."""
    if any(start <= task.input["place"] < start + 0.06 for start in harness["breaks"]):
        return 0.02
    return 0.97 if task.input["mode"] in harness["fixes"] else task.input["chance"]


def one_campaign(seed: int, tasks: int, runs: int) -> tuple[Counter, float]:
    """How each kind of change was decided, and the true gain from start to final."""
    rng = random.Random(seed)
    splits = {"dev": 24, "val": tasks, "test": 8}
    usecase = UseCase("simulated", [t for s, n in splits.items() for t in invent(rng, s, n)])

    def adapter(folder: Path):
        harness = json.loads((folder / "harness.json").read_text())
        return lambda tasks, trial: (
            Episode(t.id, state_ok=rng.random() < chance(t, harness)) for t in tasks
        )

    def improver(workspace: Path) -> Proposal:
        """Fix one reason that development tasks still fail for, change nothing that matters,
        or break 6% of the tasks."""
        path = workspace / "harness" / "harness.json"
        harness = json.loads(path.read_text())
        failing = {t.input["mode"] for t in usecase.split("dev")} - {None, *harness["fixes"]}
        kind = rng.choices(list(KINDS), list(KINDS.values()))[0]
        if kind == "useful" and failing:
            harness["fixes"].append(rng.choice(sorted(failing)))
        elif kind == "harmful":
            harness["breaks"].append(rng.uniform(0, 0.94))
        else:
            kind = "without effect"
        path.write_text(json.dumps(harness | {"version": rng.random()}))
        return Proposal(note=kind, cost_usd=0.0)

    with TemporaryDirectory() as tmp:
        start = Path(tmp) / "start"
        start.mkdir()
        (start / "harness.json").write_text('{"fixes": [], "breaks": []}')
        target = Target(usecase, start, adapter, {"model": "none"})
        trials = {"dev": 3, "val": runs, "test": 1}
        out = Path(tmp) / "out"
        result = campaign(
            target, improver, out, trials=trials, test=False, noise=False,
            max_candidates=CANDIDATES, patience=CANDIDATES,
        )  # fmt: skip
        kept = out / "candidates" / result["final"] / "harness" / "harness.json"
        final = json.loads(kept.read_text())
        decided = Counter((row["note"], row["decision"]) for row in read_ledger(out)[1:])
    others = invent(rng, "other", 2000)
    nothing = {"fixes": [], "breaks": []}
    return decided, fmean(chance(t, final) - chance(t, nothing) for t in others)


def main() -> None:
    head = ["Validation tasks", "Runs per task", *(f"Kept: {kind}" for kind in KINDS)]
    head += ["Success gained", "Ends worse than it began"]
    print(f"| {' | '.join(head)} |\n{'|---' * len(head)}|")
    with ProcessPoolExecutor(max(1, (cpu_count() or 2) // 2)) as pool:
        for tasks, runs in ((36, 3), (36, 5), (36, 10), (100, 3), (100, 5)):
            jobs = [pool.submit(one_campaign, i, tasks, runs) for i in range(CAMPAIGNS)]
            results = [job.result() for job in jobs]
            decided = sum((d for d, _ in results), Counter())
            kept = [
                decided[kind, "adopt"] / sum(n for (k, _), n in decided.items() if k == kind)
                for kind in KINDS
            ]
            gains = [gain for _, gain in results]
            worse = sum(gain < 0 for gain in gains) / len(gains)
            row = [tasks, runs, *(f"{share:.1%}" for share in kept), f"{fmean(gains):+.2f}"]
            print(f"| {' | '.join(map(str, [*row, f'{worse:.1%}']))} |", flush=True)


if __name__ == "__main__":
    main()
