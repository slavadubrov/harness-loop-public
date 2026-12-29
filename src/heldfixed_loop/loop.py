"""Improve a harness in a closed loop with the model held fixed.

One step: an improver edits a copy of the current harness, the evaluator scores the
candidate on the development tasks and then on the validation tasks, and the adoption rule
keeps it or drops it. Every candidate goes into a ledger, kept or not. The test tasks are
scored once, after the last step.

The improver works in a temporary directory. The campaign directory, with the validation
and test runs, is somewhere else on disk.
"""

from __future__ import annotations

import json
import shutil
import tempfile
import time
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, replace
from functools import cache
from importlib.metadata import version
from itertools import takewhile
from math import inf
from pathlib import Path
from typing import Any

from heldfixed import Comparison, Episode, Grade, Task, UseCase, compare, lint, run, summarize
from heldfixed.decisions import COMPARED, MIN_UNITS, gate_failures
from heldfixed.metrics import by_task, failures, measured, pareto
from heldfixed.runner import EPISODES, RAISED, Adapter, fingerprint, load, save
from heldfixed.stats import ZERO, permutation_test

from heldfixed_loop.saved import (
    Row,
    append,
    is_complete,
    now,
    read_json,
    read_ledger,
    run_cost,
    run_folder,
    saved_episodes,
    spent,
    write_json,
    write_text,
)
from heldfixed_loop.target import Finished, Improver, Proposal, Target, problems
from heldfixed_loop.workspace import copy, files, fill, patch, scrub, tree_id

TRIALS = {"dev": 3, "val": 5, "test": 5}
WAITS = (10, 60, 600)  # seconds before each new try of the runs that the provider broke
# The noise check asks for a difference that chance explains about once in 1,000 comparisons.
NOISE_LEVEL = 0.999
VERSION = f"heldfixed-loop {version('heldfixed-loop')}, heldfixed {version('heldfixed')}"
BASES = ("seed", "adopt")  # the decisions that make a candidate the base of later steps
KEPT = ("success", "pass^k", "violations", "cost_per_task", "latency_p95", "tokens_per_task")
AXES = ("success", "cost_per_task", "latency_p95")  # of a frontier


def campaign(
    target: Target,
    improver: Improver,
    out: Path | str,
    *,
    max_candidates: int = 8,
    patience: int = 3,
    max_usd: float | None = None,
    trials: Mapping[str, int] | None = None,
    screen: bool = True,
    level: float = 0.95,
    test: bool = True,
    noise: bool = True,
    feedback: bool = True,
    objective: str = "success",
    seed: Path | str | None = None,
    frontier: bool = False,
) -> dict[str, Any]:
    """Run the loop until it stops, then score the starting and the final harness on the
    test tasks. Returns the result that is also written to ``<out>/result.json``.

    The loop stops after ``max_candidates`` candidates, after ``patience`` candidates in
    a row that were not adopted, when the improver's and the evaluation's known cost
    reaches ``max_usd``, or when no development task fails. ``max_usd`` needs an adapter
    that reports what its runs cost. ``screen`` skips the validation runs of a candidate
    that does not pass more development runs than the base, so each candidate that cannot
    help costs no look at the validation tasks. ``level`` is the confidence level of the
    adoption rule's intervals.

    ``noise`` runs the starting harness on the validation tasks a second time, with new
    samples (``<out>/noise.json``). When these two runs of one harness differ by more than
    chance, something other than the harness changes the results, and the campaign stops
    before its first step.
    ``feedback=False`` is a control: the improver gets the harness and the notes of
    earlier candidates, and no result of any run.

    ``objective`` is the metric a step must improve: success by default, or a metric where
    lower is better, such as ``cost_per_task``, while success, critical violations and the
    guardrails hold (see heldfixed.compare). With a latency objective the base runs again
    next to each candidate. ``seed`` starts the campaign from another harness directory
    than ``target.seed``. ``frontier=True`` scores on the test tasks every harness that no
    other beats on success, cost per task and p95 latency (see non_dominated()), and lists
    them in the result as ``frontier``.

    A campaign that was interrupted continues when you call it again with the same
    arguments: saved runs and proposals are not repeated. After the test tasks have been
    scored it does not step again, because they are no longer unseen.

    ``finished`` in the result is False when the campaign stopped before its end: the noise
    check failed, the improver failed (its error is in ``<out>/errors.jsonl``), or the provider
    kept breaking runs. The same call continues it in the last two cases.
    """
    out, start = Path(out), Path(target.seed if seed is None else seed)
    counts = TRIALS | dict(trials or {})
    limits = {"max_candidates": max_candidates, "patience": patience}
    _check(target.usecase, counts, level, max_usd, objective, limits)
    _check_target(target, start, out)
    config = {
        "usecase": target.usecase.name,
        "usecase_version": target.usecase.version,
        "fingerprints": {s: fingerprint(target.usecase.split(s)) for s in counts},
        "frozen": dict(target.frozen),
        "trials": counts,
        "level": level,
        "seed": tree_id(files(start)),
        "objective": objective,
        "noise": noise,
        "rule": {
            "gates": target.usecase.gates,
            "guardrails": target.usecase.guardrails,
            "margin": target.usecase.margin,
        },
        "screen": screen,
        "feedback": feedback,
        "frontier": frontier,
        "improver": _description(improver),
        "version": VERSION,
    }
    config = _open(out, config, {"seed_dir": scrub(str(start))} if seed is not None else {})
    c = _Campaign(target, out, config, read_ledger(out), max_usd)
    if (out / "result.json").exists():
        return read_json(out / "result.json") | {"spent": spent(out, c.rows)}
    chosen = out / "finalizing.json"  # the final harness, while the test tasks run
    result: dict[str, Any] = read_json(chosen) if chosen.exists() else {}
    try:
        if not result:
            if not c.rows:
                c.start(start)
            why = c.search(improver, max_candidates, patience)
            result = {"finished": True, "stopped": why, "final": c.base}
        if not test:
            return result | {"spent": spent(out, c.rows)}
        write_json(chosen, result)
        result["test"] = c.final_test(result["final"])
        if frontier:
            result["frontier"] = c.frontier()
    except _Stopped as exc:
        stopped = {"finished": False, "stopped": str(exc), "final": c.base}
        return stopped | {"spent": spent(out, c.rows)}
    result["spent"] = spent(out, c.rows)
    write_json(out / "result.json", result)
    chosen.unlink()
    return result


class _Stopped(Exception):
    """The campaign cannot go on now, and says why."""


def _check(
    usecase: UseCase,
    trials: Mapping[str, int],
    level: float,
    max_usd: float | None,
    objective: str,
    limits: Mapping[str, int],
) -> None:
    """Refuse a campaign that cannot give a right answer before it spends anything."""
    for split, n in trials.items():
        if not usecase.split(split):
            raise ValueError(f"the use case has no tasks in split {split!r}")
        if type(n) is not int or n < 1:
            raise ValueError(f"trials of {split!r} must be a positive whole number, not {n!r}")
    if (units := usecase.independent("val")) < MIN_UNITS:
        raise ValueError(
            f"split 'val' has {units} independent tasks; a change is kept on at least {MIN_UNITS}"
        )
    if not 0 < level < 1:
        raise ValueError(f"level must be between 0 and 1, not {level!r}")
    for name, n in limits.items():
        if type(n) is not int or n < 0:
            raise ValueError(f"{name} must be a whole number from 0, not {n!r}")
    if max_usd is not None and not 0 <= max_usd < inf:
        raise ValueError(f"max_usd must be a number of dollars from 0, not {max_usd!r}")
    if objective not in ("success", *COMPARED):
        raise ValueError(f"objective {objective!r}: use success or one of {', '.join(COMPARED)}")
    if errors := [f for f in lint(usecase) if f.level == "error"]:
        found = "; ".join(f"{f.message} ({', '.join(f.tasks)})" for f in errors)
        raise ValueError(f"the tasks would make the result wrong: {found}")


def _check_target(target: Target, start: Path, out: Path) -> None:
    """Refuse files and a setup that would stop the campaign after it has begun."""
    if not files(start):
        raise ValueError(f"no files in the starting harness {start}")
    if target.reference and not Path(target.reference).is_dir():
        raise ValueError(f"the reference {target.reference} is not a folder")
    # A copy of the start would copy itself, and the improver would read the validation runs.
    for name, folder in (("starting harness", start), ("reference", target.reference)):
        if folder and out.resolve().is_relative_to(Path(folder).resolve()):
            raise ValueError(f"{out} is inside the {name}; choose another folder")
    if not target.frozen.get("model"):
        raise ValueError("frozen must name the model")
    if found := problems(target, start):
        raise ValueError(f"validate refuses the starting harness: {'; '.join(found)}")


def _description(improver: Improver) -> Any:
    """What a campaign records about its improver, and expects again when it continues."""
    named = improver if hasattr(improver, "__qualname__") else type(improver)
    return getattr(improver, "describe", None) or f"{named.__module__}.{named.__qualname__}"


def _open(out: Path, config: dict[str, Any], notes: dict[str, Any]) -> dict[str, Any]:
    """Write the setup of a campaign, or refuse to continue it under a different one.
    ``notes`` are recorded and may change. Returns the setup as it is saved."""
    path = out / "campaign.json"
    try:
        asked = json.loads(json.dumps(config))
    except TypeError as exc:
        raise ValueError(f"the setup of a campaign is saved as JSON: {exc}") from None
    if not path.exists():
        out.mkdir(parents=True, exist_ok=True)
        write_json(path, asked | notes | {"started": now()})
        return read_json(path)
    saved = read_json(path)
    used = ("candidates/001/proposal.json", "finalizing.json", "result.json")
    if not any((out / name).exists() for name in used):  # no improver has done anything yet
        saved["improver"] = asked["improver"]
    for key, value in asked.items():
        if saved.get(key) != value:
            raise ValueError(f"{path} was started with a different {key}; use a new folder")
    write_json(path, saved)
    return saved


@dataclass
class _Campaign:
    """A campaign in progress. ``config`` is its setup as campaign.json holds it, and
    ``rows`` is the ledger."""

    target: Target
    out: Path
    config: dict[str, Any]
    rows: list[Row]
    max_usd: float | None

    @property
    def base(self) -> str:
        """The harness that the next change starts from."""
        return next((r["id"] for r in reversed(self.rows) if r["decision"] in BASES), "000")

    def harness(self, cid: str) -> Path:
        return self.out / "candidates" / cid / "harness"

    def file(self, row: Row) -> None:
        """Add a candidate to the ledger."""
        self.rows.append(row)
        append(self.out / "ledger.jsonl", row)

    # -- scoring --------------------------------------------------------------------------

    def score(
        self, cid: str, split: str, folder: Path | None = None, *, again: bool = False
    ) -> list[Grade]:
        """Run a harness on one split, or only what a saved run of it misses. ``folder``
        replaces the usual place of the runs. ``again`` takes new samples: the adapter gets
        trial numbers after the first ones."""
        folder = folder or run_folder(self.out, cid, split)
        usecase, episodes = self.target.usecase, []
        if is_complete(folder):
            episodes = saved_episodes(folder, cid, split, self.config, usecase)
        if not episodes or any(e.infra_error for e in episodes):
            episodes = self._collect(cid, split, folder, again)
        return usecase.grade(episodes)

    def _collect(self, cid: str, split: str, folder: Path, again: bool) -> list[Episode]:
        """Run the tasks until every run has ended or failed. A run that the provider broke says
        nothing about the harness, so it is repeated. The starting harness shows whose fault it
        is. If it ends no task now, nobody could, and the failed runs count as broken. If it ends
        the tasks of the broken runs, and the same runs break before and after that, the harness
        breaks them itself: they have failed."""
        trials = self.config["trials"][split]
        settings = {"trials": trials, "split": split, "out": folder, "resume": True}
        first, before, works, waits = trials if again else 0, 0, False, iter(WAITS)
        while True:
            episodes = self._run(cid, self.target.usecase, first, **settings)
            outage = False
            # Case 1: runs failed. Does the starting harness still end some task now?
            if failed := [e for e in episodes if _failed(e)]:
                # Broken until the answer is there: an interruption must not make them failures.
                _mark(failed, True, episodes, folder)
                outage = not any(self._start_ends(split, failed[:3]))
                _mark(failed, outage, episodes, folder)
            lost = [e for e in episodes if e.infra_error]
            if not lost:
                return episodes
            # Case 2: the same runs broke as last time, and the start ended their tasks in between.
            # Then the harness breaks them itself.
            same, before = len(lost) == before and not outage, len(lost)
            if same and works:
                _mark(lost, False, episodes, folder)
                return episodes
            if works := same and all(self._start_ends(split, lost)):
                continue
            # Case 3: the provider is down. Wait and run them again, or stop after the last wait.
            # When the start never ended a run, a wrong key or adapter is likelier than an outage.
            never_ran = (cid, split) == ("000", "dev") and len(lost) == len(episodes)
            if never_ran or (wait := next(waits, None)) is None:
                why = scrub(lost[0].error or "no message")[:500]
                raise _Stopped(
                    f"{len(lost)} of {len(episodes)} runs of candidate {cid} on {split} broke:"
                    f" {why}; run the campaign again to resume"
                )
            time.sleep(wait)

    def _start_ends(self, split: str, runs: list[Episode]) -> list[bool]:
        """Whether the starting harness ends the tasks of these runs now: those that it has ended
        before, and others up to three. [False] when it never ended any."""
        wanted = {e.task_id for e in runs}
        for place in (split, *TRIALS):
            folder = run_folder(self.out, "000", place)
            saved = load(folder) if (folder / EPISODES).exists() else []
            if done := dict.fromkeys(e.task_id for e in saved if _ended(e)):
                chosen = sorted(done, key=lambda t: t not in wanted)[: max(3, len(wanted))]
                tasks = [t for t in self.target.usecase.tasks if t.id in chosen]
                usecase = replace(self.target.usecase, tasks=tasks)
                new = int(time.time())  # an adapter may have saved its replies by trial
                return [_ended(e) for e in self._run("000", usecase, new, trials=1, split=place)]
        return [False]

    def _run(self, cid: str, usecase: UseCase, first: int = 0, **settings: Any) -> list[Episode]:
        """Run a harness, with trial numbers from ``first``. Every trial gets a new copy of it: no
        run sees what an earlier trial wrote. The copies are outside the campaign, because the
        improver reads the errors of a run, and their paths must not say where the validation
        runs are."""
        with tempfile.TemporaryDirectory(prefix="heldfixed-loop-") as tmp:

            @cache
            def made(trial: int) -> Adapter:
                folder = Path(tempfile.mkdtemp(dir=tmp)) / cid / "harness"
                return self.target.adapter(copy(self.harness(cid), folder))

            def adapter(tasks: list[Task], trial: int) -> Iterable[Episode]:
                episodes = made(trial)(tasks, first + trial)
                return map(_sound, episodes) if isinstance(episodes, Iterable) else episodes

            return run(usecase, {cid: adapter}, frozen=self.target.frozen, **settings)

    def brief(self, grades: list[Grade]) -> dict[str, Any]:
        """The part of a summary that the ledger keeps."""
        s, objective = summarize(grades, self.target.usecase.metrics), self.config["objective"]
        out = {m: s[m] for m in KEPT} | {"success_ci": list(s["success_ci"]), "k": s["k"]}
        if objective != "success":  # None while a cost is unknown for any run
            out[objective] = measured(s, objective)
        return out | {"failing": sorted(failures(grades))}

    def deltas(self, c: Comparison) -> dict[str, list[float]]:
        """The part of a comparison that the ledger keeps."""
        kept = {*KEPT, self.config["objective"]}
        return {m: [delta[0], *delta[1]] for m, delta in c.deltas.items() if delta and m in kept}

    def decide(self, old: list[Grade], new: list[Grade], *, step: bool) -> Comparison:
        rule = {"level": self.config["level"], "objective": self.config["objective"]}
        return compare(self.target.usecase, old, new, step=step, **rule)

    def start(self, source: Path) -> None:
        """Copy the starting harness into the campaign and score it."""
        seed = self.harness("000")
        if not seed.exists():
            with tempfile.TemporaryDirectory(dir=self.out) as tmp:
                staged = copy(source, Path(tmp) / "harness")
                seed.parent.mkdir(parents=True, exist_ok=True)
                staged.rename(seed)
        if tree_id(files(seed)) != self.config["seed"]:
            raise ValueError(f"{seed}: saved seed differs from the starting harness")
        row = _blank("000", None)
        row.update(decision="seed", reasons=["the starting harness"], tree=self.config["seed"])
        self.evaluate(row)
        self.file(row)

    def noise_differs(self) -> bool:
        """Whether the starting harness differs from itself on new samples of the validation
        tasks by more than chance."""
        file = self.out / "noise.json"
        if not file.exists():
            began = time.perf_counter()
            again = self.out / "candidates" / "000" / "val-again"
            first, second = self.score("000", "val"), self.score("000", "val", again, again=True)
            level, objective = self.config["level"], self.config["objective"]
            c, differ = same_harness_twice(self.target.usecase, first, second, level, objective)
            seconds = round(time.perf_counter() - began, 1)
            found = {"differ": differ, "delta": self.deltas(c), "episodes": len(second)}
            write_json(file, found | {"seconds": seconds})
        return read_json(file)["differ"]

    # -- the steps ------------------------------------------------------------------------

    def search(self, improver: Improver, max_candidates: int, patience: int) -> str:
        """Take steps up to one of the limits. Returns why the search ended."""
        self._check_known("dev")  # the limit in dollars may be new
        if self.config["noise"] and self.noise_differs():
            raise _Stopped(
                "the noise check failed: two runs of the starting harness differ by more than"
                " chance; find what else changes the results (the environment, the provider,"
                " the adapter), then start again in a new folder"
            )
        while (why := self.enough(max_candidates, patience)) is None:
            row = self.propose(improver)
            if row is None:
                return "the improver has nothing more to propose"
            if not row["decision"]:
                self.evaluate(row)
            self.file(row)
        return why

    def enough(self, max_candidates: int, patience: int) -> str | None:
        """Why the loop ends here, or None."""
        tried = self.rows[1:]
        if len(tried) >= max_candidates:
            return f"reached {max_candidates} candidates"
        if len([*takewhile(lambda r: r["decision"] != "adopt", reversed(tried))]) >= patience:
            return f"{patience} candidates in a row were not adopted"
        costs = spent(self.out, self.rows)
        cost = costs["improver_usd"] + costs["eval_usd"]
        if self.max_usd is not None and cost >= self.max_usd:
            return f"spent ${cost:.2f} of ${self.max_usd:.2f}"
        base = next(r for r in self.rows if r["id"] == self.base)
        if self.config["objective"] == "success" and not base["dev"]["failing"]:
            return "no development task fails"
        return None

    def propose(self, improver: Improver) -> Row | None:
        """The next candidate, with a decision when it cannot be scored. None when the
        improver has nothing more to propose."""
        row = _blank(f"{len(self.rows):03d}", self.base)
        folder = self.harness(row["id"]).parent
        saved = folder / "proposal.json"
        if saved.exists():  # an interrupted step has paid for it
            return read_json(saved)
        shutil.rmtree(folder, ignore_errors=True)  # what an interrupted step left behind
        with tempfile.TemporaryDirectory(prefix="heldfixed-loop-") as tmp:
            ws = Path(tmp).resolve()
            self._show(ws, folder)
            try:
                proposal = _ask(improver, ws)
            except Finished:
                shutil.rmtree(folder)
                return None
            row["improver"], error = asdict(proposal) | {"note": ""}, proposal.error
            if error is None:
                try:
                    self._take(row, proposal, ws, folder)
                    write_json(saved, row)
                    return row
                except OSError as exc:  # harness/ is a file, or the disk is full
                    error = _message(exc)
        # An improver that failed proposed nothing: it is not a candidate, it must not count
        # toward patience, and it must not send the campaign on to the test tasks. Its cost
        # counts.
        error = error or "it gave no error message"
        append(self.out / "errors.jsonl", row | {"decision": "error", "reasons": [error]})
        shutil.rmtree(folder, ignore_errors=True)
        raise _Stopped(f"the improver failed: {error}; run the campaign again to resume")

    def _show(self, ws: Path, folder: Path) -> None:
        """Fill the workspace, and keep a record of it in the campaign."""
        dev = self.score(self.base, "dev") if self.config["feedback"] else None
        objective = self.config["objective"]
        fill(
            ws,
            self.target,
            self.harness(self.base),
            self.rows,
            self.base,
            dev=dev,
            objective=objective,
        )
        shutil.copytree(  # without the harness, which is in the parent's folder
            ws, folder / "seen", ignore=lambda d, names: ["harness"] if Path(d) == ws else []
        )

    def _take(self, row: Row, proposal: Proposal, ws: Path, folder: Path) -> None:
        """Copy a change out of the workspace, and decide about one that cannot be scored."""
        note, harness = ws / "NOTE.md", ws / "harness"
        row["note"] = proposal.note or (note.read_text("utf-8", "replace") if note.exists() else "")
        harness.mkdir(exist_ok=True)  # the improver may have deleted it
        new = files(copy(harness, folder / "harness"))
        diff, row["files"] = patch(files(self.harness(self.base)), new)
        write_text(folder / "patch.diff", diff)
        write_text(folder / "NOTE.md", row["note"])
        row["tree"] = tree_id(new)
        same = next((r["id"] for r in self.rows if r["tree"] == row["tree"]), None)
        if not row["files"]:
            row.update(decision="invalid", reasons=["the improver changed nothing in harness/"])
        elif same:
            row.update(decision="invalid", reasons=[f"the same files as candidate {same}"])
        elif found := problems(self.target, harness):
            row.update(decision="invalid", reasons=found)

    def evaluate(self, row: Row) -> None:
        """Score a candidate on development, then on validation, and decide. The starting
        harness has no parent and is only scored."""
        began, folder = time.perf_counter(), self.harness(row["id"]).parent
        self._score_and_decide(row, folder)
        ran = [folder / name for name in ("dev", "dev-base", "val", "val-base")]
        episodes = [e for f in ran if (f / EPISODES).exists() for e in load(f)]
        row["eval"] = run_cost(episodes, time.perf_counter() - began)

    def _score_and_decide(self, row: Row, folder: Path) -> None:
        cid, parent, objective = row["id"], row["parent"], self.config["objective"]

        def of_parent(split: str) -> list[Grade]:
            """Latency changes over a day, so both are measured at about the same time."""
            again = folder / f"{split}-base" if objective.startswith("latency") else None
            return self.score(parent, split, again)

        dev = self.score(cid, "dev")
        if not parent:
            self._check_known("dev")
        row["dev"] = self.brief(dev)
        if parent and self.config["screen"]:
            new, old = (summarize(g, self.target.usecase.metrics) for g in (dev, of_parent("dev")))
            if why := screened(objective, new, old):
                row.update(decision="screened", reasons=[f"{why}; validation was not run"])
                return
        val = self.score(cid, "val")
        row["val"] = self.brief(val)
        if not parent:
            self._check_known("val")
            return
        c = self.decide(of_parent("val"), val, step=True)
        delta = self.deltas(c) | {"better": c.better, "worse": c.worse}
        row.update(decision=c.decision, reasons=c.reasons, delta=delta)

    def _check_known(self, split: str) -> None:
        """Refuse a rule on a metric that the runs of the starting harness do not hold: no
        candidate could be kept, and a limit in dollars would never be reached."""
        usecase, start = self.target.usecase, self.score("000", split)
        s = summarize(start, usecase.metrics)
        needed = {self.config["objective"], *usecase.gates, *usecase.guardrails} & {*COMPARED}
        if split == "val":  # what a candidate changes is measured here
            needed |= {*usecase.guardrails}
        for metric in sorted(needed):
            if measured(s, metric) is None:
                raise ValueError(
                    f"{metric} is unknown for the starting harness, and a gate, a guardrail or the"
                    " objective needs it; report what it needs for every run, or change the rule,"
                    " then start in a new folder"
                )
        if self.max_usd is not None and all(g.episode.cost_usd is None for g in start):
            raise ValueError(
                "max_usd cannot limit this campaign, because no run reports its cost; set"
                " cost_usd in every episode, 0.0 for a free run, and start in a new folder, or"
                " continue without max_usd"
            )

    # -- the end --------------------------------------------------------------------------

    def final_test(self, final: str) -> dict[str, Any]:
        """Score the starting and the final harness on the test tasks, once. Whether other
        tasks gain too is the question of a release, so its rule decides, and not a step's."""
        usecase, seed = self.target.usecase, self.score("000", "test")
        result: dict[str, Any] = {"000": self.brief(seed)}
        best = seed
        if final != "000":
            best = self.score(final, "test")
            c = self.decide(seed, best, step=False)
            result[final] = self.brief(best)
            result |= {"delta": self.deltas(c), "decision": c.decision, "reasons": c.reasons}
        result["misses"] = gate_failures(summarize(best, usecase.metrics), usecase.gates)
        return result

    def frontier(self) -> list[dict[str, Any]]:
        """The start and every candidate that was scored on validation; of those, the
        eligible() and non_dominated() ones, each scored on the test tasks."""
        usecase = self.target.usecase
        val = {r["id"]: self.score(r["id"], "val") for r in self.rows if r["val"]}
        sums = {cid: summarize(grades, usecase.metrics) for cid, grades in val.items()}
        return [
            {"id": cid, "val": self.brief(val[cid]), "test": self.brief(self.score(cid, "test"))}
            for cid in non_dominated(eligible(usecase, sums))
        ]


def _ended(e: Episode) -> bool:
    return e.error is None and e.status != "error" and not e.infra_error


def _failed(e: Episode) -> bool:
    """Whether the harness failed, as far as the adapter can tell. An exception counts too: a
    harness that raises now and then would otherwise run again until it does not."""
    return not _ended(e) and (not e.infra_error or (e.error or "").startswith(RAISED))


def _mark(runs: list[Episode], broken: bool, episodes: list[Episode], folder: Path) -> None:
    """Record whether these runs of a set say nothing about the harness, or have failed."""
    for e in runs:
        e.infra_error = broken
    save(episodes, folder)


def _sound(e: Any) -> Any:
    """The episode, or a failed run in its place when it cannot be saved: a harness may return
    anything as its reply."""
    if isinstance(e, Episode):
        try:
            Episode.from_dict(json.loads(json.dumps(e.to_dict(), allow_nan=False)))
        except (TypeError, ValueError) as exc:
            why = f"the run cannot be saved: {exc}"[:300]
            return Episode(e.task_id, status="error", error=why)
    return e


def _ask(improver: Improver, workspace: Path) -> Proposal:
    """What the improver reports. An exception in it is a proposal that failed."""
    began = time.perf_counter()
    try:
        proposal = improver(workspace) or Proposal()
        if not isinstance(proposal, Proposal):
            raise TypeError(f"an improver returns a Proposal, not {proposal!r}")
    except Finished:
        raise
    except Exception as exc:
        proposal = Proposal(error=_message(exc))
    if proposal.seconds is None:
        proposal.seconds = time.perf_counter() - began
    return proposal


def _message(exc: Exception) -> str:
    return scrub(f"{type(exc).__name__}: {exc}")[:500]


def _blank(cid: str, parent: str | None) -> Row:
    return {
        "id": cid,
        "parent": parent,
        "decision": "",
        "reasons": [],
        "note": "",
        "files": [],
        "tree": "",
        "improver": None,
        "dev": None,
        "val": None,
        "delta": None,
        "eval": run_cost([], 0.0),
        "at": now(),
    }


# -- rules that a report applies again ------------------------------------------------------


def screened(objective: str, dev: Mapping[str, Any], base: Mapping[str, Any]) -> str | None:
    """Why a candidate's development summary does not earn validation runs, or None.
    For success, it must pass more development runs than the base. For another objective,
    its value must be lower than the base's and its success no lower."""
    new, old = dev["success"], base["success"]
    if objective == "success":
        above = new - old > ZERO
        return None if above else f"development success {new:.2f} is not above the base's {old:.2f}"
    if old - new > ZERO:
        return f"development success {new:.2f} is below the base's {old:.2f}"
    new, old = measured(dev, objective), measured(base, objective)
    if new is not None and old is not None and old - new > ZERO:
        return None
    shown = ["unknown" if v is None else f"{v:.4g}" for v in (new, old)]
    return "development {} {} is not below the base's {}".format(objective, *shown)


def same_harness_twice(
    usecase: UseCase, first: list[Grade], second: list[Grade], level: float, objective: str
) -> tuple[Comparison, bool]:
    """Two runs of one harness: their difference, and whether it is more than chance.

    The rule of a step is no test of that. It adopts or rejects a harness that did not change
    in 8% of comparisons with 36 tasks and in 20% with 100, and a gate, a guardrail or one
    task can keep it from seeing a large difference. So this compares the passed runs of every
    task, in both directions, and the values of another objective."""
    c = compare(usecase, first, second, step=True, level=level, objective=objective)
    a, b = (by_task(g for g in grades if not g.dropped) for grades in (first, second))
    runs = [[[g.passed for g in side[t]] for t in a if t in b] for side in (a, b)]
    differ = min(permutation_test(*runs), permutation_test(*runs[::-1])) <= 1 - NOISE_LEVEL
    if objective != "success":
        strict = compare(usecase, first, second, step=True, level=NOISE_LEVEL, objective=objective)
        low, high = delta[1] if (delta := strict.deltas[objective]) else (0.0, 0.0)
        differ = differ or low > 0 or high < 0
    return c, differ


def eligible(
    usecase: UseCase, summaries: Mapping[str, Mapping[str, Any]]
) -> dict[str, Mapping[str, Any]]:
    """The harnesses of one campaign that miss no gate the start clears and add no critical
    violation. Only these can be on a frontier."""

    def missed(s: Mapping[str, Any]) -> set[str]:
        return {m for m, bar in usecase.gates.items() if gate_failures(s, {m: bar})}

    start = summaries["000"]
    return {
        cid: s
        for cid, s in summaries.items()
        if missed(s) <= missed(start) and s["violations"] <= start["violations"]
    }


def non_dominated(summaries: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """The harnesses that no other beats on success, cost per task and p95 latency, as in
    heldfixed.metrics.pareto. One without a known value of all three is left out."""
    known = {
        name: s
        for name, s in summaries.items()
        if all(measured(s, metric) is not None for metric in AXES)
    }
    return pareto(known, *AXES) if known else []
