"""What a user gives to a campaign: the harness to improve, how to score it, an improver."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from heldfixed import UseCase
from heldfixed.runner import Adapter


@dataclass
class Target:
    """What the loop improves and how to score it.

    ``usecase`` is a heldfixed use case whose tasks carry the splits ``dev``, ``val``
    and ``test``. ``seed`` is the directory of the starting harness. ``adapter`` turns a
    harness directory into a heldfixed adapter that runs it. ``frozen`` names what
    stays fixed, at least the model. ``reference`` is a directory of read-only material
    for the improver. ``validate`` returns the problems of a harness directory before any
    run, for example a changed model. ``brief`` says what the harness is for."""

    usecase: UseCase
    seed: Path
    adapter: Callable[[Path], Adapter]
    frozen: dict[str, Any]
    brief: str = ""
    reference: Path | None = None
    validate: Callable[[Path], list[str]] | None = None


@dataclass
class Proposal:
    """What an improver reports about one change. The change itself is on disk."""

    note: str = ""
    cost_usd: float | None = None  # None means unknown, which is not the same as zero
    seconds: float | None = None
    model: str = ""
    denied: list[str] = field(default_factory=list)  # tool calls the sandbox refused
    error: str | None = None


Improver = Callable[[Path], Proposal | None]  # edits <workspace>/harness in place


class Finished(Exception):
    """Raised by an improver that has nothing more to propose."""


def problems(target: Target, harness: Path) -> list[str]:
    """What ``validate`` says about a harness. A file that it cannot read is a problem too."""
    if target.validate is None:
        return []
    try:
        return list(target.validate(harness))
    except (Exception, SystemExit) as exc:  # it may load the code of the candidate
        return [f"validate raised {exc!r}"]
