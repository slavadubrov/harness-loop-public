"""The folder of a campaign: its ledger, its runs and what they cost."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from heldfixed import Episode, UseCase
from heldfixed.runner import EPISODES, MANIFEST, load, read_manifest

Row = dict[str, Any]  # one candidate, a line of the ledger


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text("utf-8"))


def write_text(path: Path, text: str) -> None:
    """Replace the file only after all of it is written. Text from a model may hold half of an
    emoji, which UTF-8 cannot write: that becomes its escape, which JSON reads back."""
    with NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        errors="backslashreplace",
        dir=path.parent,
        delete_on_close=False,
    ) as stream:
        stream.write(text)
        # Close before renaming on Windows. The context removes the file on failure.
        stream.close()
        Path(stream.name).replace(path)


def write_json(path: Path, data: Mapping[str, Any]) -> None:
    write_text(path, json.dumps(data, indent=2) + "\n")


def append(path: Path, row: Row) -> None:
    old = path.read_text("utf-8") if path.exists() else ""
    write_text(path, old + json.dumps(row, ensure_ascii=False) + "\n")


def _lines(path: Path) -> list[Row]:
    text = path.read_text("utf-8") if path.exists() else ""
    return [json.loads(line) for line in text.split("\n") if line.strip()]


def read_ledger(out: Path | str) -> list[Row]:
    """Every candidate of a campaign, in order. Row 0 is the starting harness."""
    return _lines(Path(out) / "ledger.jsonl")


def run_folder(out: Path, cid: str, split: str) -> Path:
    """Where the runs of a harness on one split are."""
    return out / "test" / cid if split == "test" else out / "candidates" / cid / split


def is_complete(folder: Path) -> bool:
    """Whether a run was saved in ``folder`` and reached its end."""
    saved = (folder / MANIFEST).exists() and (folder / EPISODES).exists()
    return saved and bool(read_manifest(folder).get("finished"))


def saved_episodes(
    folder: Path, cid: str, split: str, config: Mapping[str, Any], usecase: UseCase
) -> list[Episode]:
    """Read one complete saved run, including each requested task on every trial."""
    manifest = read_manifest(folder)
    trials = config["trials"][split]
    required = {
        "harnesses": [cid],
        "split": split,
        "trials": trials,
        "fingerprint": config["fingerprints"][split],
        **{key: config[key] for key in ("frozen", "usecase", "usecase_version")},
    }
    for key, value in required.items():
        if manifest.get(key) != value:
            raise ValueError(f"{folder}: run manifest differs from the campaign's {key}")
    episodes = load(folder)
    expected = {(cid, task.id, trial) for task in usecase.split(split) for trial in range(trials)}
    found = {(e.harness, e.task_id, e.trial) for e in episodes}
    if len(episodes) != len(expected) or found != expected:
        raise ValueError(f"wrong or incomplete task and trial coverage: {folder}")
    return episodes


def run_cost(episodes: Sequence[Episode], seconds: float) -> dict[str, Any]:
    known = [e.cost_usd for e in episodes if e.cost_usd is not None]
    return {
        "episodes": len(episodes),
        "cost_usd": sum(known),
        "unknown_cost": len(episodes) - len(known),
        "seconds": round(seconds, 1),
    }


def spent(out: Path, rows: Iterable[Row]) -> dict[str, Any]:
    """Known dollars and how many costs are unknown, for the improver and the runs."""
    rows = list(rows)
    props = [r["improver"] for r in rows + _lines(out / "errors.jsonl") if r["improver"]]
    runs = [r["eval"] for r in rows]
    # The ledger has the runs of each candidate. The other phases keep their own episodes.
    for folder in (out / "candidates" / "000" / "val-again", *(out / "test").glob("*")):
        if is_complete(folder):
            manifest = read_manifest(folder)
            began, ended = (datetime.fromisoformat(manifest[k]) for k in ("started", "finished"))
            runs.append(run_cost(load(folder), (ended - began).total_seconds()))

    def total(items: list[dict[str, Any]], key: str) -> Any:
        return sum(item[key] or 0 for item in items)

    return {
        "improver_usd": total(props, "cost_usd"),
        "improver_unknown": sum(p["cost_usd"] is None for p in props),
        "improver_seconds": total(props, "seconds"),
        "eval_usd": total(runs, "cost_usd"),
        "eval_unknown": total(runs, "unknown_cost"),
        "eval_seconds": total(runs, "seconds"),
        "eval_episodes": total(runs, "episodes"),
    }
