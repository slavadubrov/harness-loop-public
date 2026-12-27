"""Harness directories, and the workspace in which an improver edits a copy of one.

The workspace holds only what the improver may see: the harness, the development feedback,
the history and the target's reference material.
"""

from __future__ import annotations

import difflib
import hashlib
import os
import shutil
import tempfile
from collections.abc import Sequence
from io import StringIO
from pathlib import Path
from typing import Any

from heldfixed import Grade, digest
from heldfixed.runner import save

from heldfixed_loop.saved import write_text
from heldfixed_loop.target import Target

SKIP = shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store")
NO_NEWLINE = "\n\\ No newline at end of file\n"  # what git and patch expect in a diff

TASK = """# Improve this harness

{brief}

You are one step of an improvement loop. {feedback}{goal}

Rules:

- Edit only files under `harness/`. Everything else here is read-only material: a change
  outside `harness/` is thrown away.
- Make one focused change{aim}. A small change is easier to judge than a rewrite.
- Do not write for the development tasks themselves: no task ids, no copied inputs, no
  hard-coded answers. The change is scored on other tasks that you cannot see, and a
  change that only fits the development tasks is dropped.
- The model, its settings and the environment are fixed. Do not change which model is
  called or how it is configured.
- `history.md` lists what was tried before and how it was decided. Do not repeat a change
  that was dropped.
- `reference/`, when present, describes what the harness may call.

When you are done, write `NOTE.md` in this directory: one short paragraph on what you
changed and which failures it should fix.
"""
SEEN = (
    "The harness in `harness/` was run on the\ndevelopment tasks. `feedback/dev.md` lists"
    " the tasks it fails, the checks that failed and\nsample runs; `feedback/dev.jsonl`"
    " holds every run in full."
)
BLIND = "No results of earlier runs are available: improve the harness from its code alone."
GOAL = (
    "\n\nThis campaign lowers `{metric}`. Success must not fall and no new critical violation"
    " may appear{guardrails}. A change that lowers `{metric}` but breaks one of these is dropped."
)


def copy(source: Path, to: Path) -> Path:
    """Copy a harness directory without caches. A link becomes what it points to."""
    return shutil.copytree(source, to, ignore=SKIP, ignore_dangling_symlinks=True)


def files(root: Path) -> dict[str, bytes]:
    """Every file of a harness directory by relative path, as copy() would copy it."""
    out = {}
    for folder, folders, names in os.walk(root, followlinks=True):
        skip = SKIP(folder, [*folders, *names])
        folders[:] = [name for name in folders if name not in skip]
        for path in (Path(folder, name) for name in names if name not in skip):
            if path.is_file():  # and no broken link
                out[path.relative_to(root).as_posix()] = path.read_bytes()
    return dict(sorted(out.items()))


def tree_id(tree: dict[str, bytes]) -> str:
    """The same id for the same files, wherever they are."""
    h = hashlib.sha256()
    for path, data in sorted(tree.items()):
        h.update(os.fsencode(path) + b"\0" + data + b"\0")
    return h.hexdigest()[:12]


def patch(old: dict[str, bytes], new: dict[str, bytes]) -> tuple[str, list[dict[str, Any]]]:
    """A unified diff of two harness directories, and the lines added and removed in
    each changed file."""
    text, changed = "", []
    for path in sorted(p for p in old.keys() | new.keys() if old.get(p) != new.get(p)):
        names = (
            f"a/{path}" if path in old else "/dev/null",
            f"b/{path}" if path in new else "/dev/null",
        )
        diff = [*difflib.unified_diff(_lines(old.get(path)), _lines(new.get(path)), *names)]
        text += "".join(line if line.endswith("\n") else line + NO_NEWLINE for line in diff)
        signs = [line[0] for line in diff[2:]]  # after the two lines with the names
        changed.append({"path": path, "added": signs.count("+"), "removed": signs.count("-")})
    return text, changed


def _lines(data: bytes | None) -> list[str]:
    return [*StringIO((data or b"").decode(errors="replace"))]  # only \n ends a line


def fill(
    ws: Path,
    target: Target,
    parent: Path,
    rows: Sequence[dict[str, Any]],
    base: str,
    *,
    dev: Sequence[Grade] | None,
    objective: str,
) -> None:
    """Put into an empty workspace what the improver may see. ``dev`` is None when the
    results of the runs are withheld from it."""
    copy(parent, ws / "harness")
    if target.reference:
        copy(target.reference, ws / "reference")
    if dev is not None:
        (ws / "feedback").mkdir()
        write_text(ws / "feedback" / "dev.md", digest(dev, samples=2))
        save([g.episode for g in dev], ws / "feedback" / "dev.jsonl")
    write_text(ws / "history.md", _history(rows, base, decisions=dev is not None))
    goal, aim = "", " that should fix failures listed in `feedback/dev.md`" * (dev is not None)
    if objective != "success":
        limits = [
            f"`{metric}` may change by {op} {limit:+g}"
            for metric, (op, limit) in target.usecase.guardrails.items()
        ]
        held = "; the guardrails must hold: " + "; ".join(limits) if limits else ""
        goal = GOAL.format(metric=objective, guardrails=held)
        aim = f" that should lower `{objective}`"
    feedback = BLIND if dev is None else SEEN
    task = TASK.format(brief=target.brief.strip(), feedback=feedback, goal=goal, aim=aim)
    write_text(ws / "TASK.md", task)


def _history(rows: Sequence[dict[str, Any]], base: str, decisions: bool) -> str:
    lines = ["# Candidates so far", "", f"The harness in `harness/` is candidate {base}.", ""]
    if len(rows) == 1:
        lines.append("Nothing was tried yet: it is the starting harness.")
    for r in rows[1:]:
        changed = ", ".join(f"{f['path']} (+{f['added']} -{f['removed']})" for f in r["files"])
        title = f"## Candidate {r['id']}, a change to {r['parent']}"
        lines += [
            title + (f": {r['decision']}" if decisions else ""),
            r["note"].strip() or "(no note)",
            "",
            f"Changed: {changed or 'nothing'}",
            *(["Decision: " + "; ".join(r["reasons"])] if decisions else []),
            "",
        ]
    return "\n".join(lines) + "\n"


def scrub(text: str) -> str:
    """Error text for the record, without this machine's directory names."""
    for path, name in (
        (Path.cwd(), "."),
        (Path.home(), "~"),
        (Path(tempfile.gettempdir()), "<tmp>"),
    ):
        if path != Path(path.anchor):  # a container often starts in the root folder
            text = text.replace(str(path.resolve()), name).replace(str(path), name)
    return text
