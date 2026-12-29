"""Rebuild a saved campaign's numbers from its episodes: a Markdown report and one figure.

Nothing here calls a model. The episodes of every candidate are graded again with the use
case, each decision is taken again with the adoption rule and compared with the ledger.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from html import escape
from math import floor, log10
from pathlib import Path
from typing import Any

from heldfixed import Comparison, Grade, UseCase, compare, comparison, summarize, table, tag_table
from heldfixed.figures import frontier_svg
from heldfixed.metrics import decimals, measured
from heldfixed.report import LABELS, markdown_table
from heldfixed.runner import comparable, read_manifest

from heldfixed_loop.loop import BASES, eligible, non_dominated, same_harness_twice, screened
from heldfixed_loop.saved import (
    Row,
    is_complete,
    read_json,
    read_ledger,
    run_folder,
    saved_episodes,
    spent,
    write_text,
)

MARK = {
    "seed": "start",
    "adopt": "adopted",
    "reject": "rejected",
    "inconclusive": "inconclusive",
    "screened": "screened on dev",
    "invalid": "invalid",
}
UNVERIFIED = "unverified"  # the rule asks for validation runs that the campaign did not make
Entry = dict[str, Any]


def regrade(usecase: UseCase, out: Path | str) -> dict[str, Any]:
    """The saved campaign graded again: one entry per candidate with its development and
    validation summaries, the decision taken now, and whether the ledger agrees."""
    replay = _Replay(usecase, Path(out))
    entries, base = [], None
    for row in replay.rows:
        entry = replay.entry(row)
        entry["off_path"] = row["parent"] not in (None, base)
        if entry["decision"] in BASES and not entry["off_path"]:
            base = row["id"]
        entries.append(entry)
    result = replay.out / "result.json"
    recorded = read_json(result) if result.exists() else {}
    again, noise = replay.noise()
    return {
        "config": replay.config,
        "entries": entries,
        "test": replay.test(recorded),
        "final": base,
        "recorded": recorded,
        "spent": spent(replay.out, replay.rows),
        "noise": noise,
        "again": again,
    }


class _Replay:
    """The saved runs of a campaign, graded with ``usecase``."""

    def __init__(self, usecase: UseCase, out: Path) -> None:
        self.usecase, self.out = usecase, out
        # The first campaigns improved success only and did not record an objective.
        self.config: dict[str, Any] = {"objective": "success"} | read_json(out / "campaign.json")
        self.rows = read_ledger(out)
        self.runs: dict[str, dict[str, list[Grade]]] = {}  # by candidate and split

    def graded(self, folder: Path, cid: str, split: str) -> list[Grade]:
        episodes = saved_episodes(folder, cid, split, self.config, self.usecase)
        return self.usecase.grade(episodes)

    def entry(self, row: Row) -> Entry:
        """One candidate. ``agrees`` is None when it has no runs to decide with."""
        cid, parent = row["id"], row["parent"]
        runs, repeated = {}, 0
        self.runs[cid] = runs
        for split in ("dev", "val"):
            folder = run_folder(self.out, cid, split)
            if is_complete(folder):
                runs[split] = self.graded(folder, cid, split)
                resumed = read_manifest(folder).get("resumed", [])
                repeated += sum(at["repeated"].get(cid, 0) for at in resumed)
            elif row[split] is not None or parent is None:
                raise ValueError(f"missing {split} runs: {folder}")
        entry = {"row": row, "decision": row["decision"], "comparison": None, "agrees": None}
        entry["repeated"] = repeated
        entry |= {split: summarize(gs, self.usecase.metrics) for split, gs in runs.items()}
        if "dev" in runs:
            entry |= self._decision(cid, parent) if parent else {"decision": "seed"}
            if entry["decision"] != UNVERIFIED:
                entry["agrees"] = entry["decision"] == row["decision"]
        elif row["decision"] != "invalid":
            raise ValueError(f"candidate {cid}: missing development episodes")
        return entry

    def _decision(self, cid: str, parent: str) -> Entry:
        """What the campaign would decide now about a candidate that it scored."""
        if parent not in self.runs:
            raise ValueError(f"candidate {cid}: missing parent {parent}")
        new, old = self.runs[cid], dict(self.runs[parent])
        objective, level = self.config["objective"], self.config["level"]
        # With a latency objective the base ran again next to the candidate.
        folder = self.out / "candidates" / cid
        if is_complete(folder / "dev-base"):  # harness-loop made none
            old["dev"] = self.graded(folder / "dev-base", parent, "dev")
        dev = [summarize(runs["dev"], self.usecase.metrics) for runs in (new, old)]
        if self.config["screen"] and (why := screened(objective, *dev)):
            return {"decision": "screened", "reason": why}
        if "val" not in new:
            why = "the current screen requires validation; no validation runs exist"
            return {"decision": UNVERIFIED, "reason": why}
        if objective.startswith("latency"):
            old["val"] = self.graded(folder / "val-base", parent, "val")
        c, strict = (
            compare(self.usecase, old["val"], new["val"], step=True, level=lv, objective=objective)
            for lv in (level, _strict_level(level, len(self.rows) - 1))
        )
        return {"decision": c.decision, "comparison": c, "strict": strict.decision}

    def test(self, recorded: Mapping[str, Any]) -> dict[str, list[Grade]]:
        folders = sorted(f for f in (self.out / "test").glob("*") if is_complete(f))
        if "test" in recorded:
            members = {m["id"] for m in recorded.get("frontier", [])}
            if {f.name for f in folders} != {"000", recorded["final"], *members}:
                raise ValueError("missing or unexpected final test runs")
        return {f.name: self.graded(f, f.name, "test") for f in folders}

    def noise(self) -> tuple[list[Grade], tuple[Comparison, bool] | None]:
        """The second runs of the starting harness, and the check of both."""
        folder = self.out / "candidates" / "000" / "val-again"
        if is_complete(folder):
            first, again = self.runs["000"]["val"], self.graded(folder, "000", "val")
            level, objective = self.config["level"], self.config["objective"]
            return again, same_harness_twice(self.usecase, first, again, level, objective)
        if (self.out / "noise.json").exists():
            raise ValueError("missing runs of the recorded noise check")
        return [], None


def _strict_level(level: float, tried: int) -> float:
    """The level at which all candidates of a campaign share one error rate."""
    return 1 - (1 - level) / max(tried, 1)


# -- the report -----------------------------------------------------------------------------


def report(usecase: UseCase, out: Path | str) -> str:
    """Write ``REPORT.md`` and ``trajectory.svg`` into the campaign folder and return the
    report's text."""
    out = Path(out)
    r = regrade(usecase, out)
    parts = [*_summary(usecase, r), *_candidates(r["entries"]), *_tests(usecase, r)]
    if "frontier" in r["recorded"]:
        parts += _frontier(usecase, out, r)
    text = "\n\n".join(parts) + "\n"
    write_text(out / "REPORT.md", text)
    write_text(out / "trajectory.svg", trajectory_svg(r["entries"], r["config"]["objective"]))
    return text


def _summary(usecase: UseCase, r: Mapping[str, Any]) -> Iterator[str]:
    config, costs, tried = r["config"], r["spent"], r["entries"][1:]
    trials, objective = config["trials"], config["objective"]
    adopted = sum(e["row"]["decision"] == "adopt" for e in tried)
    supported = sum(e["decision"] == "adopt" and not e["off_path"] for e in tried)
    again, test = len(r["again"]), sum(map(len, r["test"].values()))
    facts = [
        f"Saved use case: `{config['usecase']}` v{config['usecase_version']}. "
        f"Regraded with `{usecase.name}` v{usecase.version}.",
        f"Model held fixed: `{config['frozen'].get('model')}`",
        f"Runs per task: {trials['dev']} on development, {trials['val']} on validation,"
        f" {trials['test']} on test",
        f"Adoption rule: one step of a loop, intervals at {config['level']:.2%}"
        + (f"; objective `{objective}`" if objective != "success" else ""),
        f"The campaign proposed {_count(len(tried), 'candidate')} and adopted {adopted}. "
        f"Regrading supports {supported} on the recorded path.",
        f"Improver: ${costs['improver_usd']:.2f} in {costs['improver_seconds'] / 60:.1f} minutes."
        + _unknown(costs["improver_unknown"], "attempt"),
        f"Evaluation: ${costs['eval_usd']:.4f} in {costs['eval_seconds'] / 60:.1f} minutes, for"
        f" {costs['eval_episodes'] - again - test} runs of candidates, {again} of the noise"
        f" check and {test} on the test tasks." + _unknown(costs["eval_unknown"], "run"),
        *_stop(r),
        *_noise(r["noise"]),
        *_strict(tried, config["level"]),
    ]
    yield f"# Campaign on {config['usecase']}"
    yield "\n".join("- " + fact for fact in facts)


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}" + "s" * (n != 1)


def _unknown(n: int, noun: str) -> str:
    return f" The cost of {_count(n, noun)} is unknown and not included." if n else ""


def _stop(r: Mapping[str, Any]) -> Iterator[str]:
    if why := r["recorded"].get("stopped"):
        yield f"Recorded stop: {why}"
        final = next(e for e in r["entries"] if e["row"]["id"] == r["recorded"]["final"])
        if why == "no development task fails" and final["dev"]["success"] < 1:
            yield (
                "Under the current checks, the recorded final harness still fails development"
                " runs. This stopping condition no longer holds."
            )


def _noise(check: tuple[Comparison, bool] | None) -> Iterator[str]:
    if check:
        c, differ = check
        verdict = "differ by more than chance: do not trust the decisions below"
        yield (
            "Noise check, two runs of the starting harness: success"
            f" {_difference(c)}. The runs "
            + (verdict if differ else "do not differ by more than chance.")
        )


def _strict(tried: Sequence[Entry], level: float) -> Iterator[str]:
    """Decisions that would change if the campaign's candidates shared one error rate."""
    if tried:
        moved = [
            f"{e['row']['id']} ({e['decision']} becomes {e['strict']})"
            for e in tried
            if e.get("strict", e["decision"]) != e["decision"]
        ]
        yield (
            f"With intervals at {_strict_level(level, len(tried)):.2%}, sensitivity check across"
            f" {_count(len(tried), 'candidate')}: {', '.join(moved) or 'the same decisions'}"
        )


def _candidates(entries: Sequence[Entry]) -> Iterator[str]:
    head = ("Candidate", "Change to", "Development success", "Validation success")
    head += ("Difference on validation", "Decision", "Why")
    yield "## Every candidate"
    yield (
        "Development screens and validation decisions are recomputed from saved runs. A decision"
        " without grading evidence is marked as recorded only. Test scores describe the"
        " harnesses the campaign actually tested."
    )
    yield markdown_table(head, map(_candidate, entries))
    yield "## What each candidate changed"
    for e in entries[1:]:
        row = e["row"]
        changed = ", ".join(f"`{f['path']}` (+{f['added']} -{f['removed']})" for f in row["files"])
        yield (
            f"**{row['id']}** ({_mark(e)}). {' '.join(row['note'].split())}\n"
            f"Files: {changed or 'none'}. Diff: `candidates/{row['id']}/patch.diff`."
        )


def _candidate(e: Entry) -> list[str]:
    row, c = e["row"], e["comparison"]
    remark = ""
    if e["agrees"] is False or e["decision"] == UNVERIFIED:
        remark = f" (ledger: {row['decision']})"
    elif e["agrees"] is None:
        remark = " (recorded only)"
    if e["off_path"]:
        remark += " (parent differs under regrading)"
    val = "not run"
    if "val" in e:
        lo, hi = e["val"]["success_ci"]
        val = f"{e['val']['success']:.2f} ({lo:.2f} to {hi:.2f})"
    why = e.get("reason") or "; ".join(c.reasons if c else row["reasons"])
    if e["repeated"]:
        why += f"; runs that broke and were repeated: {e['repeated']}"
    return [
        row["id"],
        row["parent"] or "",
        f"{e['dev']['success']:.2f}" if "dev" in e else "not run",
        val,
        _difference(c) if c else "",
        _mark(e) + remark,
        " ".join(why.split()),
    ]


def _mark(e: Entry) -> str:
    return MARK.get(e["decision"], e["decision"])


def _difference(c: Comparison) -> str:
    return f"{c.diff:+.2f} ({c.ci[0]:+.2f} to {c.ci[1]:+.2f})"


def _tests(usecase: UseCase, r: Mapping[str, Any]) -> Iterator[str]:
    runs, final, config = r["test"], r["recorded"].get("final"), r["config"]
    if runs:
        yield "## Test tasks, scored once"
        yield table({cid: summarize(grades, usecase.metrics) for cid, grades in runs.items()})
        if any(task.tags for task in usecase.split("test")):
            yield tag_table(runs)
    if final != "000" and {"000", final} <= runs.keys():
        rule = {"level": config["level"], "objective": config["objective"]}
        yield comparison(compare(usecase, runs["000"], runs[final], **rule))


# -- the frontier ---------------------------------------------------------------------------


def _frontier(usecase: UseCase, out: Path, r: Mapping[str, Any]) -> Iterator[str]:
    """The frontier section of a campaign's report, and its two figures."""
    yield "## The frontier"
    members = [m["id"] for m in r["recorded"]["frontier"]]
    if not members:
        yield "It is empty: no harness has a known success, cost per task and p95 latency."
        return
    val = {e["row"]["id"]: e["val"] for e in r["entries"] if "val" in e}
    test = {cid: summarize(r["test"][cid], usecase.metrics) for cid in members}
    cols = ("success", "$ per task", "p95 latency, s", "tokens per task")
    head = ["Candidate", *(f"{split} {c}" for split in ("Validation", "Test") for c in cols)]
    yield (
        "The start and the candidates scored on validation that miss no gate the start clears"
        " and add no critical violation. Of those, these are the ones that no other beats on"
        " validation success, cost per task and p95 latency at once. Each was scored on the"
        " test tasks."
    )
    yield markdown_table(head, ([cid, *_cells(val[cid]), *_cells(test[cid])] for cid in members))
    titles = {"frontier-cost.svg": "cost per task", "frontier-latency.svg": "p95 latency"}
    if drawn := figures(test, out):
        yield "\n".join(f"![Test success against {titles[name]}]({name})" for name in drawn)


def _cells(s: Mapping[str, Any]) -> list[str]:
    """Success, cost per task, p95 latency and tokens per task, as table cells."""
    shown = {"cost_per_task": "${:.5f}", "latency_p95": "{:.2f}", "tokens_per_task": "{:.0f}"}
    values = ((form, measured(s, metric)) for metric, form in shown.items())
    return [f"{s['success']:.2f}", *("unknown" if v is None else f.format(v) for f, v in values)]


def figures(summaries: Mapping[str, Mapping[str, Any]], out: Path) -> list[str]:
    """Write test success against cost per task and against p95 latency as SVG files. Returns
    the names of those that have something to show."""
    out.mkdir(parents=True, exist_ok=True)
    drawn = []
    for name, x in (
        ("frontier-cost.svg", "cost_per_task"),
        ("frontier-latency.svg", "latency_p95"),
    ):
        if any(measured(s, x) is not None for s in summaries.values()):
            write_text(out / name, frontier_svg(summaries, x, "success"))
            drawn.append(name)
    return drawn


def across(
    usecase: UseCase, folders: Sequence[Path], split: str = "test"
) -> tuple[str, dict[str, dict[str, Any]]]:
    """Every harness with saved runs on ``split`` in several campaigns of one target, as
    a table that marks the harnesses no other beats on success, cost per task and p95
    latency. As in one campaign, a harness that misses a gate which its start clears, or
    adds a critical violation, gets no mark. Campaigns must share the frozen setup and the
    task fingerprints. A harness that several campaigns ran, by its files, appears once, with
    the first campaign's runs. Returns the table and the summaries; makes no model calls."""
    names = [out.name for out in folders]
    if "" in names or len({*names}) < len(names):
        names = [str(out) for out in folders]
    sums, trees, fair = {}, {}, {}
    first = None
    for name, out in zip(names, folders, strict=True):
        replay, own = _Replay(usecase, out), {}
        for cid in (row["id"] for row in replay.rows):
            if is_complete(folder := run_folder(out, cid, split)):
                manifest = read_manifest(folder)
                first = first or manifest
                comparable(first, manifest)
                own[cid] = summarize(replay.graded(folder, cid, split), usecase.metrics)
        if "000" not in own:
            raise ValueError(f"{out} has no saved runs on {split}")
        for row in replay.rows:
            if row["id"] in own and row["tree"] not in trees.values():
                label = f"{name}/{row['id']}"
                sums[label], trees[label] = own[row["id"]], row["tree"]
        fair |= {f"{name}/{cid}": s for cid, s in eligible(usecase, own).items()}
    front = non_dominated({label: s for label, s in sums.items() if label in fair})
    head = ("Harness", "Tree", "Success", "$ per task", "p95 latency, s", "Tokens per task")
    rows = (
        [label, trees[label], *_cells(s), "yes" if label in front else ""]
        for label, s in sums.items()
    )
    return markdown_table((*head, "Frontier"), rows), sums


# -- the figure -----------------------------------------------------------------------------

# Light colours in the attributes; a reader whose system prefers dark gets the others.
_STYLE = (
    "<style>@media (prefers-color-scheme:dark){svg{fill:#e6edf3}.bg{fill:#0d1117}"
    ".mut{fill:#9da7b3}.grid{stroke:#30363d}.ink{stroke:#e6edf3}.dot{fill:#e6edf3}"
    ".hole{fill:#0d1117;stroke:#e6edf3}.keep{stroke:#3fb950}.kept{fill:#3fb950}}</style>"
)
_WIDTH, _HEIGHT, _LEFT, _RIGHT, _TOP, _BOTTOM = 720, 400, 64, 696, 76, 336


def trajectory_svg(entries: Sequence[Entry], metric: str = "success") -> str:
    """A metric of every candidate on the validation tasks, in the order they were proposed,
    with its 95% interval. A filled mark is a harness that became the base, a hollow one was
    dropped, and the stepped line is the base's value. A candidate without validation runs
    gets a tick on the axis."""
    known = {
        e["row"]["id"]: (value, *e["val"][f"{metric}_ci"])
        for e in entries
        if "val" in e and (value := measured(e["val"], metric)) is not None
    }
    highest = max((hi for _, _, hi in known.values()), default=1.0)
    top = 1.0 if metric == "success" else _round_up(highest)
    step = (_RIGHT - _LEFT) / max(len(entries), 1)

    def y(value: float) -> float:
        return _BOTTOM - value / top * (_BOTTOM - _TOP)

    base, line, marks = None, [], []
    for i, e in enumerate(entries):
        x, cid = _LEFT + step * (i + 0.5), e["row"]["id"]
        kept = e["decision"] in BASES and not e["off_path"]
        if kept:
            base = known.get(cid, (None,))[0]
        if base is not None:
            line += [f"{x + side:.1f},{y(base):.1f}" for side in (-step / 2, step / 2)]
        marks += _name(x, cid, _mark(e))
        if cid in known:
            value, low, high = known[cid]
            label = f"{value:.{decimals(metric)}f}"
            marks += _point(x, (y(value), y(low), y(high)), label, kept)
        else:
            marks.append(_tick(x))
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {_WIDTH} {_HEIGHT}"'
        ' font-family="system-ui, sans-serif" font-size="12" fill="#1f2328"'
        f' role="img">{_STYLE}',
        f'<rect class="bg" width="{_WIDTH}" height="{_HEIGHT}" fill="#ffffff"/>',
        f'<text x="{_LEFT}" y="24" font-size="15" font-weight="600">'
        f"Every candidate on the validation tasks: {LABELS[metric]}</text>",
        f'<text class="mut" x="{_LEFT}" y="42" fill="#59636e">Filled: base under regrading.'
        " Hollow: other candidate. Tick: no value. Bars: 95% interval over tasks.</text>",
        *(_gridline(y(top * share), f"{top * share:g}") for share in (0, 0.25, 0.5, 0.75, 1)),
        f'<polyline class="keep" points="{" ".join(line)}" fill="none" stroke="#1a7f37"'
        ' stroke-width="2"/>',
        *marks,
    ]
    return "".join(parts) + "</svg>\n"


def _round_up(value: float) -> float:
    """The next number whose quarters are short: 0.002 for 0.00175."""
    unit = 10.0 ** floor(log10(value)) if value > 0 else 1.0
    return next(n * unit for n in (1, 2, 4, 8, 10) if n * unit >= value)


def _gridline(y: float, label: str) -> str:
    return (
        f'<line class="grid" x1="{_LEFT}" x2="{_RIGHT}" y1="{y:.1f}" y2="{y:.1f}"'
        ' stroke="#d1d9e0"/>'
        f'<text class="mut" x="{_LEFT - 8}" y="{y + 4:.1f}" text-anchor="end"'
        f' fill="#59636e">{label}</text>'
    )


def _name(x: float, cid: str, mark: str) -> list[str]:
    return [
        f'<text x="{x:.1f}" y="{_BOTTOM + 18}" text-anchor="middle">{escape(cid)}</text>',
        f'<text class="mut" x="{x:.1f}" y="{_BOTTOM + 34}" text-anchor="middle"'
        f' font-size="10.5" fill="#59636e">{escape(mark)}</text>',
    ]


def _tick(x: float) -> str:
    return (
        f'<line class="ink" x1="{x:.1f}" x2="{x:.1f}" y1="{_BOTTOM - 6}" y2="{_BOTTOM + 2}"'
        ' stroke="#1f2328" stroke-width="2"/>'
    )


def _point(x: float, heights: tuple[float, float, float], label: str, kept: bool) -> list[str]:
    y, low, high = heights
    at = f'cx="{x:.1f}" cy="{y:.1f}"'
    return [
        f'<line class="ink" x1="{x:.1f}" x2="{x:.1f}" y1="{low:.1f}" y2="{high:.1f}"'
        ' stroke="#1f2328"/>',
        f'<circle class="kept" {at} r="6" fill="#1a7f37"/>'
        if kept
        else f'<circle class="hole" {at} r="5.5" fill="#ffffff" stroke="#1f2328"'
        ' stroke-width="1.5"/>',
        f'<text x="{x:.1f}" y="{min(high, y - 3) - 6:.1f}" text-anchor="middle"'
        f' font-size="11">{label}</text>',
    ]
