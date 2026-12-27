"""Improvers: what edits the harness in one step of the loop.

An improver is a function ``(workspace) -> Proposal``. It changes files under
``<workspace>/harness`` and may write ``<workspace>/NOTE.md``. The loop copies the
harness back out and ignores every other change.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from heldfixed_loop.target import Finished, Improver, Proposal
from heldfixed_loop.workspace import scrub

PROMPT = "Read TASK.md in this directory and do what it says."


@dataclass
class Described:
    """An improver and what a campaign records about it. A campaign that continues must have
    an improver with the same record, so limits and versions do not belong there."""

    propose: Improver
    describe: dict[str, Any]

    def __call__(self, workspace: Path) -> Proposal | None:
        return self.propose(workspace)


def _program(
    argv: Sequence[str], timeout: float
) -> Callable[[Path], subprocess.CompletedProcess[str]]:
    """A program to run in a workspace. A missing one is an error before a campaign starts."""
    if not argv:
        raise ValueError("the improver's command is empty")
    found = shutil.which(argv[0])
    if found is None:
        raise FileNotFoundError(f"no program {argv[0]!r} to run as the improver")
    full = [str(Path(found).absolute()), *argv[1:]]

    def start(workspace: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            full,
            cwd=workspace,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )

    return start


# Claude Code's restricted mode removes the tools that run commands and confines the
# file tools to the working directory, so the improver can read and edit the workspace
# and nothing else. The loop keeps the campaign directory outside it.
CLAUDE_FLAGS = (
    "--restricted",
    "--strict-mcp-config",
    "--permission-mode",
    "acceptEdits",
    "--tools",
    "Read,Edit,Write,Glob,Grep",
    "--output-format",
    "json",
    "--no-session-persistence",
)


def claude_code(
    model: str = "sonnet", *, budget_usd: float = 1.5, timeout: float = 1200.0
) -> Improver:
    """Claude Code, headless and restricted, as the improver. ``budget_usd`` caps one
    proposal; the cost it reports is what the calls cost at list price."""
    argv = ["claude", "-p", PROMPT, *CLAUDE_FLAGS, "--model", model]
    start = _program([*argv, "--max-budget-usd", str(budget_usd)], timeout)

    def propose(workspace: Path) -> Proposal:
        r = start(workspace)
        try:
            reply = json.loads(r.stdout)
        except json.JSONDecodeError:
            detail = scrub((r.stderr or r.stdout).strip())[-500:]
            return Proposal(error=detail or f"no JSON response (exit {r.returncode})")
        if isinstance(reply, list):  # the user's "verbose" setting: the result is the last message
            reply = reply[-1]
        ended = reply.get("subtype", "success")  # or the limit that it reached
        failed = r.returncode or reply.get("is_error") or ended != "success"
        why = (
            reply.get("result")
            or "; ".join(reply.get("errors") or [])
            or r.stderr.strip()
            or f"Claude Code ended with {ended} and exit code {r.returncode}"
        )
        return Proposal(
            cost_usd=reply.get("total_cost_usd"),
            model=", ".join(reply.get("modelUsage") or {}) or model,
            denied=[
                f"{d.get('tool_name')} {json.dumps(local(d.get('tool_input'), workspace))}"
                for d in reply.get("permission_denials") or []
            ],
            error=scrub(str(why))[-500:] if failed else None,
        )

    return Described(propose, {"kind": "claude-code", "model": model})


def command(argv: Sequence[str], *, timeout: float = 1200.0) -> Improver:
    """Any command-line agent: it runs in the workspace and edits ``harness/`` there.
    Its cost is unknown to the loop, and so is what it can read: sandbox it yourself."""

    start = _program(argv, timeout)

    def propose(workspace: Path) -> Proposal:
        r = start(workspace)
        return Proposal(
            error=(scrub(r.stderr.strip())[-500:] or f"command exited with {r.returncode}")
            if r.returncode
            else None
        )

    return Described(propose, {"kind": "command", "argv": list(argv)})


def scripted(steps: Iterable[Callable[[Path], str]]) -> Improver:
    """Prepared changes, one per step: each function edits the harness directory it is
    given and returns its note. For tests, replays and a hand-written baseline."""
    prepared = list(steps)

    def propose(workspace: Path) -> Proposal:
        # The history says which step is next, also after an interruption.
        history = (workspace / "history.md").read_text("utf-8")
        tried = len(re.findall(r"^## Candidate \d+, a change to \d+", history, re.MULTILINE))
        if tried >= len(prepared):
            raise Finished
        note = prepared[tried](workspace / "harness")
        return Proposal(note=note, cost_usd=0.0, model="scripted")

    return Described(propose, {"kind": "scripted"})


def local(value: object, workspace: Path) -> object:
    """A refused tool call without the machine's directory names: a path inside the
    workspace becomes relative, and one outside keeps its last two parts."""
    if isinstance(value, dict):
        return {k: local(v, workspace) for k, v in sorted(value.items())}
    if isinstance(value, str) and value.startswith("/"):
        path = Path(value)
        if path.is_relative_to(workspace):
            return str(path.relative_to(workspace))
        return "<outside the workspace>/" + "/".join(path.parts[-2:])
    return value
