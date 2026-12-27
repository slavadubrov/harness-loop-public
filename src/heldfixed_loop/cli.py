"""The ``heldfixed-loop`` command.

``run`` starts or continues a campaign and writes its report. ``report`` rebuilds the report
from the saved runs, ``show`` prints the ledger or one candidate, and ``frontier`` compares
the harnesses of several campaigns. Only ``run`` calls a model.

``run`` exits with 1 when a failure stopped the campaign before its end. Every other error
exits with 1 too, and a wrong option with 2.
"""

from __future__ import annotations

import argparse
import shlex
import sys
from importlib.metadata import version
from pathlib import Path
from typing import Any

from heldfixed.cli import execute, load_object

from heldfixed_loop.agent import openai_agent
from heldfixed_loop.improvers import claude_code, command
from heldfixed_loop.loop import campaign
from heldfixed_loop.report import MARK, across, figures, report
from heldfixed_loop.saved import read_ledger
from heldfixed_loop.target import Improver, Target


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    return execute("heldfixed-loop", lambda: args.command(args))


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="heldfixed-loop",
        description="Improve an agent harness in a closed loop with the model held fixed.",
    )
    p.add_argument(
        "--version", action="version", version=f"heldfixed-loop {version('heldfixed-loop')}"
    )
    commands = p.add_subparsers(required=True, metavar="COMMAND")

    def add(name: str, function: Any, text: str, target: bool = True) -> argparse.ArgumentParser:
        c = commands.add_parser(name, help=text, description=text)
        c.set_defaults(command=function)
        if target:
            c.add_argument("target", help="module:NAME of the Target")
        return c

    c = add("run", _run, "start or continue a campaign, then write its report")
    c.add_argument("out", type=Path, help="the folder of the campaign")
    c.add_argument("--backend", choices=("openai", "claude"), default="openai", help="the improver")
    c.add_argument("--improver", help="a command that edits harness/, instead of --backend")
    c.add_argument("--model", help="the improver's model: gpt-6.2-sol or sonnet by default")
    c.add_argument("--reasoning-effort", default="medium", help="for the openai improver")
    c.add_argument("--step-budget-usd", type=float, default=1.5, help="the most for one proposal")
    c.add_argument("--trials", type=trials, help="runs per task, such as dev=2,val=3,test=3")
    c.add_argument("--max-candidates", type=int, default=8)
    c.add_argument("--patience", type=int, default=3, help="stop after so many without a gain")
    c.add_argument("--max-usd", type=float, help="stop when the campaign has cost so much")
    c.add_argument("--objective", default="success", help="the metric that a step improves")
    c.add_argument("--level", type=float, default=0.95, help="the confidence level of a decision")
    c.add_argument("--seed", type=Path, help="start from the harness in this folder")
    c.add_argument("--frontier", action="store_true", help="test every harness nothing beats")
    c.add_argument("--no-screen", action="store_true", help="run validation for every candidate")
    c.add_argument("--no-noise", action="store_true", help="skip the second run of the start")
    c.add_argument("--no-feedback", action="store_true", help="show the improver no results")
    c.add_argument("--no-test", action="store_true", help="leave the test tasks unscored")

    c = add("report", _report, "rebuild REPORT.md and trajectory.svg from the saved runs")
    c.add_argument("out", type=Path, help="the folder of the campaign")

    c = add("show", _show, "print the ledger, or one candidate with its diff", target=False)
    c.add_argument("out", type=Path, help="the folder of the campaign")
    c.add_argument("candidate", nargs="?", help="a candidate, such as 003")

    c = add("frontier", _frontier, "the harnesses of several campaigns that no other beats")
    c.add_argument("folders", nargs="+", type=Path, help="the folders of the campaigns")
    c.add_argument("--split", choices=("val", "test"), default="test", help="the runs to read")
    c.add_argument("--out", type=Path, help="write two figures to this folder")
    return p


def trials(text: str) -> dict[str, int]:
    """dev=2,val=3 as a dictionary. A ValueError makes argparse name the option."""
    return {split: int(n) for split, n in (part.split("=") for part in text.split(","))}


def _target(args: argparse.Namespace) -> Target:
    return load_object(args.target, Target, "TARGET")


def _improver(args: argparse.Namespace) -> Improver:
    if args.improver is not None:
        return command(shlex.split(args.improver))
    if args.backend == "claude":
        return claude_code(args.model or "sonnet", budget_usd=args.step_budget_usd)
    return openai_agent(
        args.model or "gpt-6.2-sol",
        reasoning_effort=args.reasoning_effort,
        budget_usd=args.step_budget_usd,
    )


def _run(args: argparse.Namespace) -> int:
    target = _target(args)
    try:
        result = campaign(
            target,
            _improver(args),
            args.out,
            max_candidates=args.max_candidates,
            patience=args.patience,
            max_usd=args.max_usd,
            trials=args.trials,
            screen=not args.no_screen,
            level=args.level,
            test=not args.no_test,
            noise=not args.no_noise,
            feedback=not args.no_feedback,
            objective=args.objective,
            seed=args.seed,
            frontier=args.frontier,
        )
    except KeyboardInterrupt:
        text = "heldfixed-loop: interrupted; the same command continues the campaign"
        raise SystemExit(text) from None
    print(f"Stopped: {result['stopped']}. Final harness: candidate {result['final']}.")
    if read_ledger(args.out):  # the start was scored
        print("\n" + report(target.usecase, args.out))
    return 0 if result["finished"] else 1


def _report(args: argparse.Namespace) -> int:
    print(report(_target(args).usecase, args.out))
    return 0


def _show(args: argparse.Namespace) -> int:
    rows = read_ledger(args.out)
    if not rows:
        raise ValueError(f"no campaign in {args.out}")
    if args.candidate is None:
        for r in rows:
            val = f"{r['val']['success']:.2f}" if r["val"] else "  - "
            note = " ".join(r["note"].split())[:90]
            print(f"{r['id']}  {MARK.get(r['decision'], r['decision']):<16} val {val}  {note}")
        return 0
    row = next((r for r in rows if r["id"] == args.candidate), None)
    if row is None:
        raise ValueError(f"no candidate {args.candidate} in {args.out}")
    print(f"Candidate {row['id']}, a change to {row['parent']}: {row['decision']}")
    print("Why: " + "; ".join(row["reasons"]))
    print("\n" + row["note"].strip() + "\n")
    diff = args.out / "candidates" / row["id"] / "patch.diff"
    print(diff.read_text("utf-8") if diff.exists() else "(the starting harness has no diff)")
    return 0


def _frontier(args: argparse.Namespace) -> int:
    text, summaries = across(_target(args).usecase, args.folders, args.split)
    print(text)
    if args.out:
        figures(summaries, args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
