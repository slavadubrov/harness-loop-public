import importlib.util
import json
import re
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from heldfixed import Check, Episode, Task, UseCase, says

from heldfixed_loop import (
    Proposal,
    Target,
    campaign,
    command,
    files,
    patch,
    read_ledger,
    regrade,
    report,
    scripted,
)
from heldfixed_loop.cli import main
from heldfixed_loop.improvers import local
from heldfixed_loop.workspace import scrub

# The toy use case: reply with the word reversed. The starting harness echoes the word,
# so it passes only the palindromes.
WORDS = {
    "dev": ["level", "stone", "river", "cloud", "noon", "table"],
    "val": ["radar", "paper", "green", "house", "civic", "light", "mouse", "plant"],
    "test": ["rotor", "stars", "bread", "chair", "kayak", "floor", "grape", "water"],
}
SEED = "def reply(word):\n    return word\n"
REVERSE = "def reply(word):\n    return word[::-1]\n"


def usecase(**kw) -> UseCase:
    tasks = [
        Task(w, w, (says(f"^{w[::-1]}$"),), split=split, tags=("same" if w == w[::-1] else "new",))
        for split, ws in WORDS.items()
        for w in ws
    ]
    return UseCase("reverse", tasks, **kw)


def adapter(harness: Path):
    def run_tasks(tasks, trial):
        spec = importlib.util.spec_from_file_location("candidate", harness / "harness.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        cost, latency = getattr(module, "COST", 0.001), getattr(module, "LATENCY", 0.1)
        return [
            Episode(t.id, reply=module.reply(t.input), cost_usd=cost, latency_s=latency)
            for t in tasks
        ]

    return run_tasks


def is_candidate(harness: Path, cid: str) -> bool:
    return cid in harness.parts


def interrupted(cid: str, split: str):
    """The adapter, stopped by Ctrl-C when it should run this candidate on this split."""

    def adapt(harness: Path):
        def run_tasks(tasks, trial):
            if is_candidate(harness, cid) and tasks[0].split == split:
                raise KeyboardInterrupt
            return adapter(harness)(tasks, trial)

        return run_tasks

    return adapt


def target(tmp_path: Path, **kw) -> Target:
    seed = tmp_path / "seed"
    seed.mkdir(exist_ok=True)
    (seed / "harness.py").write_text(SEED)
    return Target(usecase(), seed, adapter, {"model": "none"}, brief="Reverse the word.", **kw)


def write(code: str, note: str):
    def step(harness: Path) -> str:
        (harness / "harness.py").write_text(code)
        return note

    return step


def no_slices(harness: Path) -> list[str]:
    """A validate() that refuses REVERSE."""
    return ["it uses a slice"] if "::" in (harness / "harness.py").read_text() else []


def test_a_campaign_adopts_a_real_improvement_and_drops_the_rest(tmp_path):
    steps = [
        write(SEED + "\n", "a blank line"),
        write(SEED + "\n", "the blank line again"),
        write(SEED, "back to the start"),
        write("def reply(word):\n    return ''\n", "reply with nothing"),
        write(REVERSE, "reverse the word"),
    ]
    out, n = tmp_path / "run", {"dev": 2, "val": 2, "test": 2}
    result = campaign(target(tmp_path), scripted(steps), out, trials=n, patience=5)
    rows = read_ledger(out)
    assert [r["decision"] for r in rows] == [
        "seed",
        "screened",
        "invalid",
        "invalid",
        "screened",
        "adopt",
    ]
    assert rows[1]["val"] is None  # a screened candidate costs no look at validation
    assert "candidate 001" in rows[2]["reasons"][0] and rows[2]["eval"]["episodes"] == 0
    assert rows[3]["reasons"] == ["the improver changed nothing in harness/"]
    assert rows[5]["parent"] == "000" and rows[5]["delta"]["success"][1] > 0
    assert rows[5]["delta"]["better"] and not rows[5]["delta"]["worse"]
    assert result["stopped"] == "no development task fails" and result["final"] == "005"
    assert result["test"]["000"]["success"] == 0.25 and result["test"]["005"]["success"] == 1.0
    assert result["test"]["decision"] == "adopt" and result["test"]["misses"] == []
    diff = (out / "candidates" / "005" / "patch.diff").read_text()
    assert diff.count("+    return word[::-1]") == 1
    # The test tasks are scored once: a second call returns the saved result and runs nothing.
    assert campaign(target(tmp_path), scripted([]), out, trials=n, patience=5) == result


def test_the_improver_sees_feedback_and_history_but_not_validation_or_test(tmp_path):
    seen = {}

    def look(workspace: Path) -> Proposal:
        seen["files"] = sorted(files(workspace))
        seen["text"] = "".join(p.read_text() for p in workspace.rglob("*") if p.is_file())
        seen["inside_campaign"] = (tmp_path / "run") in workspace.parents
        (workspace / "TASK.md").write_text("changed")  # outside harness/: thrown away
        (workspace / "harness" / "harness.py").write_text(REVERSE)
        (workspace / "NOTE.md").write_text("reverse it")
        return Proposal(cost_usd=0.5)

    ref = tmp_path / "reference"
    ref.mkdir()
    (ref / "API.md").write_text("reply(word) returns a string")
    campaign(target(tmp_path, reference=ref), look, tmp_path / "run", max_candidates=1, test=False)
    assert seen["files"] == [
        "TASK.md",
        "feedback/dev.jsonl",
        "feedback/dev.md",
        "harness/harness.py",
        "history.md",
        "reference/API.md",
    ]
    assert "stone" in seen["text"] and "Reverse the word." in seen["text"]
    hidden = WORDS["val"] + WORDS["test"]
    assert not any(w in seen["text"] for w in hidden) and not seen["inside_campaign"]
    row = read_ledger(tmp_path / "run")[1]
    assert row["note"] == "reverse it" and row["improver"]["cost_usd"] == 0.5
    assert [f["path"] for f in row["files"]] == ["harness.py"]
    assert not (tmp_path / "run" / "result.json").exists()  # test=False leaves the test unseen


def test_a_campaign_stops_on_patience_budget_and_a_finished_improver(tmp_path):
    def worse(i):
        return write(f"def reply(word):\n    return '{i}'\n", f"always {i}")

    kw = {"trials": {"dev": 1, "val": 1, "test": 1}, "test": False}
    r = campaign(
        target(tmp_path), scripted(worse(i) for i in range(9)), tmp_path / "a", patience=2, **kw
    )
    assert r["stopped"] == "2 candidates in a row were not adopted"
    r = campaign(target(tmp_path), scripted([worse(1)]), tmp_path / "b", **kw)
    assert r["stopped"] == "the improver has nothing more to propose"
    assert [x["id"] for x in read_ledger(tmp_path / "b")] == ["000", "001"]

    def paid(workspace: Path) -> Proposal:
        (workspace / "harness" / "harness.py").write_text("def reply(word):\n    return 'x'\n")
        return Proposal(cost_usd=3.0)

    r = campaign(target(tmp_path), paid, tmp_path / "c", max_usd=2.0, **kw)
    assert r["stopped"].startswith("spent $3.0") and len(read_ledger(tmp_path / "c")) == 2


def test_a_broken_improver_and_an_invalid_candidate_are_recorded_not_scored(tmp_path):
    def broken(workspace: Path) -> Proposal:
        raise RuntimeError("no network")

    kw = {"trials": {"dev": 1, "val": 1, "test": 1}, "max_candidates": 1}
    broken.describe = {"kind": "test improver"}
    r = campaign(target(tmp_path), broken, tmp_path / "a", **kw)
    # A failed improver is not a candidate: the campaign stops, the test stays unscored,
    # and the next call picks up where it stopped.
    assert r["stopped"].startswith("the improver failed") and "no network" in r["stopped"]
    assert r["finished"] is False
    assert len(read_ledger(tmp_path / "a")) == 1 and not (tmp_path / "a" / "result.json").exists()
    assert "no network" in (tmp_path / "a" / "errors.jsonl").read_text()
    assert not (tmp_path / "a" / "candidates" / "001").exists()
    recovered = scripted([write(REVERSE, "reverse")])
    recovered.describe = broken.describe
    r = campaign(target(tmp_path), recovered, tmp_path / "a", **kw)
    assert r["finished"] and r["final"] == "001" and (tmp_path / "a" / "result.json").exists()
    kw["test"] = False

    t = target(tmp_path, validate=no_slices)
    campaign(t, scripted([write(REVERSE, "reverse")]), tmp_path / "b", **kw)
    row = read_ledger(tmp_path / "b")[1]
    assert row["decision"] == "invalid" and row["reasons"] == ["it uses a slice"]
    assert row["eval"]["episodes"] == 0


def test_a_campaign_resumes_from_its_ledger_and_refuses_a_changed_setup(tmp_path):
    kw = {"trials": {"dev": 1, "val": 1, "test": 1}, "test": False}
    out = tmp_path / "run"
    bad = write("def reply(word):\n    return ''\n", "nothing")
    campaign(target(tmp_path), scripted([bad]), out, max_candidates=1, **kw)
    (out / "candidates" / "002" / "seen").mkdir(parents=True)  # a step that was interrupted
    r = campaign(
        target(tmp_path), scripted([bad, write(REVERSE, "reverse")]), out, max_candidates=2, **kw
    )
    assert [x["decision"] for x in read_ledger(out)] == ["seed", "screened", "adopt"]
    assert r["final"] == "002"
    with pytest.raises(ValueError, match="different trials"):
        campaign(target(tmp_path), scripted([]), out, trials={"dev": 2, "val": 1, "test": 1})


def test_the_report_regrades_the_saved_runs_and_agrees_with_the_ledger(tmp_path, capsys):
    out = tmp_path / "run"
    steps = [
        write("def reply(word):\n    return word.upper()\n", "upper"),
        write(REVERSE, "reverse"),
    ]
    campaign(
        target(tmp_path), scripted(steps), out, trials={"dev": 1, "val": 1, "test": 1}, screen=False
    )
    r = regrade(usecase(), out)
    assert [e["decision"] for e in r["entries"]] == ["seed", "inconclusive", "adopt"]
    assert all(e["agrees"] for e in r["entries"]) and r["final"] == "002"
    text = report(usecase(), out)
    assert "| 002 | 000 | 1.00 | 1.00 (0.67 to 1.00) | +0.75 (" in text and "| adopted |" in text
    assert "## Test tasks, scored once" in text
    assert "**002** against **000** on 8 tasks: **adopt**" in text
    assert (out / "trajectory.svg").read_text().startswith("<svg")
    # A stricter use case decides differently, and the report says where the ledger differs.
    strict = usecase(gates={"success": (">=", 0.5)})
    assert [e["agrees"] for e in regrade(strict, out)["entries"]] == [True, True, True]
    main(["show", str(out)])
    main(["show", str(out), "002"])
    shown = capsys.readouterr().out
    assert "002  adopted" in shown and "+    return word[::-1]" in shown


def test_patch_counts_added_removed_and_new_files():
    diff, changed = patch(
        {"a.py": b"x\ny\n", "gone.py": b"z\n"}, {"a.py": b"x\nw\n", "new.py": b"n\n"}
    )
    assert changed == [
        {"path": "a.py", "added": 1, "removed": 1},
        {"path": "gone.py", "added": 0, "removed": 1},
        {"path": "new.py", "added": 1, "removed": 0},
    ]
    assert (
        "+++ b/new.py" in diff
        and "--- /dev/null" in diff
        and patch({"a": b"1"}, {"a": b"1"}) == ("", [])
    )


def test_patch_splits_lines_as_git_does(tmp_path):
    # A form feed or a line separator does not end a line, and a missing last newline is said.
    old, new = b"a\x0cb\nc\xe2\x80\xa8d\nend", b"a\x0cB\nc\xe2\x80\xa8d\nend"
    text, changed = patch({"f.txt": old}, {"f.txt": new})
    assert changed == [{"path": "f.txt", "added": 1, "removed": 1}]
    assert text.endswith("\n end\n\\ No newline at end of file\n")
    (tmp_path / "f.txt").write_bytes(old)
    subprocess.run(["patch", "-p1"], input=text.encode(), cwd=tmp_path, check=True)
    assert (tmp_path / "f.txt").read_bytes() == new


def test_scripted_steps_continue_after_an_interruption(tmp_path):
    steps = [
        write("def reply(word):\n    return 'a'\n", "a"),
        write("def reply(word):\n    return 'b'\n", "b"),
        write(REVERSE, "the improvement"),
    ]
    t, out = target(tmp_path), tmp_path / "run"
    t.adapter = interrupted("002", "dev")
    with pytest.raises(KeyboardInterrupt):
        campaign(t, scripted(steps), out, trials=ONCE)
    t.adapter = adapter
    r = campaign(t, scripted(steps), out, trials=ONCE)
    assert [row["note"] for row in read_ledger(out)[1:]] == ["a", "b", "the improvement"]
    assert r["final"] == "003"


def test_the_noise_check_runs_the_start_twice_and_the_rule_decides_nothing(tmp_path):
    seeds = []

    def adapter_with_seeds(harness: Path):
        inner = adapter(harness)

        def run_tasks(tasks, trial):
            seeds.append((tasks[0].split, trial))
            return inner(tasks, trial)

        return run_tasks

    t = target(tmp_path)
    t.adapter = adapter_with_seeds
    out, n = tmp_path / "run", {"dev": 1, "val": 2, "test": 1}
    campaign(t, scripted([]), out, trials=n, test=False)
    noise = json.loads((out / "noise.json").read_text())
    assert noise["differ"] is False and noise["delta"]["success"][0] == 0
    assert [trial for split, trial in seeds if split == "val"] == [0, 1, 2, 3]  # new samples
    assert "Noise check" in report(usecase(), out) and regrade(usecase(), out)["noise"]
    campaign(target(tmp_path), scripted([]), tmp_path / "quiet", trials=n, test=False, noise=False)
    assert not (tmp_path / "quiet" / "noise.json").exists()


def test_the_control_without_feedback_shows_no_result_of_any_run(tmp_path):
    seen = []

    def look(workspace: Path) -> Proposal:
        seen.append({p: (workspace / p).read_text() for p in files(workspace)})
        (workspace / "harness" / "harness.py").write_text(
            f"def reply(word):\n    return '{len(seen)}'\n"
        )
        return Proposal(note=f"try {len(seen)}")

    out, n = tmp_path / "run", {"dev": 1, "val": 1, "test": 1}
    campaign(target(tmp_path), look, out, max_candidates=2, trials=n, test=False, feedback=False)
    first, second = seen
    assert sorted(first) == ["TASK.md", "harness/harness.py", "history.md"]
    assert "No results of earlier runs" in first["TASK.md"] and "feedback/" not in first["TASK.md"]
    assert "try 1" in second["history.md"] and "Decision" not in second["history.md"]
    assert "screened" not in second["history.md"]
    with pytest.raises(ValueError, match="different feedback"):
        campaign(target(tmp_path), look, out, trials=n, test=False)


def test_the_report_shows_test_success_by_tag(tmp_path):
    out = tmp_path / "run"
    campaign(target(tmp_path), scripted([write(REVERSE, "reverse")]), out, trials={"dev": 1})
    text = report(usecase(), out)
    assert "| Tag | Tasks | 000 | 001 |" in text
    assert "| new | 6 | 0.000 (" in text and "| same | 2 | 1.000 (" in text
    assert "sensitivity check across 1 candidate: the same decisions" in text
    assert "proposed 1 candidate and adopted 1." in text


def test_a_refused_call_is_recorded_without_the_machines_directory_names(tmp_path):
    call = {"path": str(tmp_path / "feedback" / "dev.md"), "file_path": "/etc/hosts", "n": 3}
    assert local(call, tmp_path) == {
        "file_path": "<outside the workspace>///etc/hosts".replace("///", "/"),
        "n": 3,
        "path": "feedback/dev.md",
    }


@pytest.mark.parametrize("better", ["first", "second"])
def test_a_campaign_does_not_step_when_two_runs_of_the_start_differ(tmp_path, better):
    # Something other than the harness changed: one of the two samples passes every task.
    def changed(harness: Path):
        def run_tasks(tasks, trial):
            ok = (trial >= 3) == (better == "second")  # the second sample has later trials
            return [
                Episode(t.id, reply=t.input[::-1] if ok else t.input, cost_usd=0.0, latency_s=0.1)
                for t in tasks
            ]

        return run_tasks

    t, out = target(tmp_path), tmp_path / "run"
    t.adapter = changed
    r = campaign(t, scripted([write(REVERSE, "reverse")]), out, trials={"dev": 1, "val": 3})
    assert r["stopped"].startswith("the noise check failed") and not r["finished"]
    assert len(read_ledger(out)) == 1 and not (out / "result.json").exists()
    assert "differ by more than chance" in report(usecase(), out)


def test_the_noise_check_accepts_a_task_that_fails_by_chance(tmp_path):
    # One flaky task falls from five passed runs to none. In one campaign out of ten or more
    # that happens by chance, so it says nothing about the other tasks.
    def flaky(harness: Path):
        def run_tasks(tasks, trial):
            for e in adapter(harness)(tasks, trial):
                if e.task_id == "radar" and trial >= 5:
                    e.reply = "?"
                yield e

        return run_tasks

    t, out = target(tmp_path), tmp_path / "run"
    t.adapter = flaky
    r = campaign(t, scripted([]), out, trials={"dev": 1, "val": 5, "test": 1}, test=False)
    assert r["stopped"] == "the improver has nothing more to propose" and r["finished"]
    assert "do not differ by more than chance" in report(usecase(), out)


def secret_once(e: Episode, trial: int) -> Episode:
    return replace(e, reply="secret") if (e.task_id, trial) == ("plant", 10) else e


def one_task_worse(e: Episode, trial: int) -> Episode:
    return replace(e, reply="?") if e.task_id == "radar" else e


@pytest.mark.parametrize(
    ("change", "rules"),
    [
        (secret_once, {}),
        (one_task_worse, {}),
        (lambda e, trial: replace(e, latency_s=9.0), {"gates": {"latency_p95": ("<=", 5.0)}}),
        (lambda e, trial: replace(e, cost_usd=1.0), {"guardrails": {"cost_per_task": ("<=", 0.1)}}),
    ],
    ids=["a violation", "a task that got worse", "a gate", "a guardrail"],
)
def test_nothing_hides_that_two_runs_of_the_start_differ(tmp_path, change, rules):
    # The first sample passes 2 of 8 tasks. The second passes all of them, but for the change.
    def changed(harness: Path):
        def run_tasks(tasks, trial):
            for t, e in zip(tasks, adapter(harness)(tasks, trial), strict=True):
                yield change(replace(e, reply=t.input[::-1]), trial) if trial >= 10 else e

        return run_tasks

    t, out = target(tmp_path), tmp_path / "run"
    t.usecase = usecase(**rules)
    secret = Check("no secret", lambda e: e.reply != "secret", critical=True)
    t.usecase.tasks = [replace(task, checks=(*task.checks, secret)) for task in t.usecase.tasks]
    t.adapter = changed
    r = campaign(t, scripted([]), out, trials={"dev": 1, "val": 10}, test=False)
    assert r["stopped"].startswith("the noise check failed")
    assert "differ by more than chance" in report(t.usecase, out)


def test_a_cost_campaign_stops_when_success_differs_between_two_runs_of_the_start(tmp_path):
    def changed(harness: Path):
        def run_tasks(tasks, trial):
            for e in adapter(harness)(tasks, trial):
                yield replace(e, reply="?") if trial >= 5 else e

        return run_tasks

    t, out = target(tmp_path), tmp_path / "run"
    t.adapter, start = changed, start_at(tmp_path, REVERSE)
    settings = {"trials": {"dev": 1, "val": 5}, "objective": "cost_per_task", "seed": start}
    r = campaign(t, scripted([]), out, test=False, **settings)
    assert r["stopped"].startswith("the noise check failed")


def test_the_record_of_what_the_improver_saw_keeps_nested_folders_named_harness(tmp_path):
    ref = tmp_path / "reference"
    (ref / "lab" / "harness").mkdir(parents=True)
    (ref / "lab" / "harness" / "spec.py").write_text("SPEC = 1\n")
    out, kw = tmp_path / "run", {"trials": {"dev": 1, "val": 1, "test": 1}, "test": False}
    campaign(target(tmp_path, reference=ref), scripted([write(REVERSE, "r")]), out, **kw)
    seen = out / "candidates" / "001" / "seen"
    assert (seen / "reference" / "lab" / "harness" / "spec.py").exists()
    assert not (seen / "harness").exists()


def test_replay_recomputes_dev_screen_and_requires_validation_evidence(tmp_path):
    t = target(tmp_path)
    out = tmp_path / "run"
    campaign(t, scripted([write(SEED + "\n", "blank")]), out, max_candidates=1, test=False)
    rows = read_ledger(out)
    rows[1]["decision"] = "adopt"
    (out / "ledger.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
    entry = regrade(t.usecase, out)["entries"][1]
    assert entry["decision"] == "screened" and entry["agrees"] is False
    (out / "candidates/000/val/episodes.jsonl").unlink()
    with pytest.raises(ValueError, match="missing val runs"):
        regrade(t.usecase, out)


def test_interrupted_baseline_reuses_any_completed_split(tmp_path):
    out = tmp_path / "run"
    t = target(tmp_path)
    t.adapter = interrupted("000", "val")
    with pytest.raises(KeyboardInterrupt):
        campaign(t, scripted([]), out)
    dev = out / "candidates/000/dev/episodes.jsonl"
    saved_time = dev.stat().st_mtime_ns
    t.adapter = adapter
    campaign(t, scripted([]), out)
    assert dev.stat().st_mtime_ns == saved_time


def test_silent_command_failure_pauses_before_test(tmp_path):
    out = tmp_path / "run"
    failed = command([sys.executable, "-c", "raise SystemExit(3)"])
    r = campaign(target(tmp_path), failed, out, patience=1)
    assert "3" in r["stopped"] and "the improver failed" in r["stopped"]
    assert not (out / "test").exists()
    assert len(read_ledger(out)) == 1
    assert r["spent"]["improver_unknown"] == 1


def test_campaign_budget_counts_noise_and_final_test(tmp_path):
    out = tmp_path / "run"
    n = {"dev": 1, "val": 1, "test": 1}
    # 14 seed episodes and eight noise episodes at $0.001 each exceed the search budget.
    r = campaign(
        target(tmp_path), scripted([write(REVERSE, "reverse")]), out, trials=n, max_usd=0.020
    )
    assert "spent" in r["stopped"] and r["final"] == "000"
    assert r["spent"]["eval_episodes"] == 30
    assert r["spent"]["eval_usd"] == pytest.approx(0.030)


def test_resume_refuses_a_changed_screen_and_seed(tmp_path):
    t, out = target(tmp_path), tmp_path / "run"
    campaign(t, scripted([]), out, test=False)
    with pytest.raises(ValueError, match="screen"):
        campaign(t, scripted([]), out, screen=False)
    (t.seed / "harness.py").write_text(REVERSE)
    with pytest.raises(ValueError, match="seed"):
        campaign(t, scripted([]), out)


def test_coverage_and_provenance_are_checked_before_regrading(tmp_path):
    t, out = target(tmp_path), tmp_path / "run"
    campaign(t, scripted([]), out)
    manifest = out / "candidates/000/dev/manifest.json"
    old = manifest.read_text()
    data = json.loads(old)
    data["frozen"]["model"] = "another"
    manifest.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="frozen"):
        regrade(t.usecase, out)
    manifest.write_text(old)
    episodes = out / "test/000/episodes.jsonl"
    lines = episodes.read_text().splitlines()
    lines[0] = lines[-1]
    episodes.write_text("\n".join(lines))
    with pytest.raises(ValueError, match="coverage"):
        regrade(t.usecase, out)


def test_interruptions_preserve_proposal_and_test_selection(tmp_path):
    t, out = target(tmp_path), tmp_path / "run"
    calls = []

    def one_proposal(ws):
        calls.append("proposal")
        write(REVERSE, "")(ws / "harness")
        return Proposal(cost_usd=0.50)

    for split in ("val", "test"):
        t.adapter = interrupted("001", split)
        with pytest.raises(KeyboardInterrupt):
            campaign(t, one_proposal, out, max_candidates=1)
    assert (out / "test/000/episodes.jsonl").exists()
    t.adapter = adapter
    result = campaign(t, one_proposal, out, max_candidates=2)
    assert result["final"] == "001" and result["spent"]["improver_usd"] == 0.50
    assert calls == ["proposal"]


def test_the_figure_keeps_its_numbers_apart_from_its_heading(tmp_path):
    out = tmp_path / "run"
    campaign(target(tmp_path), scripted([write(REVERSE, "reverse")]), out, trials={"dev": 1})
    report(usecase(), out)
    figure = (out / "trajectory.svg").read_text()
    lines = {float(y) for y in re.findall(r'<text[^>]* y="([\d.]+)"', figure)}
    heading, *numbers = sorted(y for y in lines if y > 24)
    assert min(numbers) - heading >= 14


def test_replay_marks_unscored_candidates_as_recorded_only(tmp_path):
    t, out = target(tmp_path, validate=no_slices), tmp_path / "run"
    campaign(t, scripted([write(REVERSE, "reverse")]), out)
    entry = regrade(t.usecase, out)["entries"][1]
    assert entry["decision"] == "invalid" and entry["agrees"] is None
    assert "invalid (recorded only)" in report(t.usecase, out)


def test_replay_does_not_promote_a_change_from_a_different_parent(tmp_path):
    t, out = target(tmp_path), tmp_path / "run"
    first = "def reply(w):\n    return w if w == 'table' else w[::-1]\n"
    second = f"def reply(w):\n    return w[::-1] if w in {WORDS['dev']!r} else '!' + w[::-1]\n"
    campaign(
        t, scripted([write(first, "keep table"), write(second, "prefix")]), out, max_candidates=2
    )
    revised = usecase()
    revised.tasks = [
        Task(task.id, task.input, (says(f"^!{task.input[::-1]}$"),), split=task.split)
        if task.split == "val"
        else task
        for task in revised.tasks
    ]
    result = regrade(revised, out)
    assert result["entries"][2]["decision"] == "adopt"
    assert result["entries"][2]["off_path"] and result["final"] == "000"
    text = report(revised, out)
    assert "adopted 1. Regrading supports 0" in text
    assert (out / "trajectory.svg").read_text().count('class="kept"') == 1


# -- objectives, another start and the frontier ----------------------------------------------


def priced(code: str, cost: float, latency: float = 0.1) -> str:
    return code + f"COST = {cost}\nLATENCY = {latency}\n"


def start_at(tmp_path: Path, code: str) -> Path:
    start = tmp_path / "start"
    start.mkdir(exist_ok=True)
    (start / "harness.py").write_text(code)
    return start


def test_a_cost_campaign_adopts_a_cheaper_harness_and_drops_one_that_loses_success(tmp_path):
    t = target(tmp_path)
    t.usecase.guardrails = {"latency_p95": ("<=", 1.0)}
    start = start_at(tmp_path, priced(REVERSE, 0.002))
    steps = [
        write(priced(SEED, 0.0005), "cheaper, but echoes"),
        write(priced(REVERSE, 0.002) + "# same cost\n", "a comment"),
        write(priced(REVERSE, 0.001), "cheaper"),
    ]
    out, n = tmp_path / "run", {"dev": 1, "val": 1, "test": 1}
    kw = {"trials": n, "objective": "cost_per_task", "seed": start, "patience": 5}
    result = campaign(t, scripted(steps), out, **kw, max_candidates=3)
    rows = read_ledger(out)
    assert [r["decision"] for r in rows] == ["seed", "screened", "screened", "adopt"]
    assert rows[1]["reasons"][0].startswith("development success 0.33 is below the base's 1.00")
    assert rows[2]["reasons"][0].startswith("development cost_per_task 0.002 is not below")
    assert rows[3]["reasons"][0].startswith("cost_per_task is lower")
    assert rows[3]["reasons"][1].startswith("success holds")
    assert rows[3]["dev"]["cost_per_task"] == pytest.approx(0.001)
    # No development task fails from the start: only the success objective stops on that.
    assert result["stopped"] == "reached 3 candidates" and result["final"] == "003"
    # 8 test tasks cannot show that the cheaper harness passes as often on others.
    assert result["test"]["decision"] == "inconclusive"
    assert result["test"]["reasons"][0].startswith("cheaper per task")
    assert json.loads((out / "noise.json").read_text())["differ"] is False
    task = (out / "candidates" / "001" / "seen" / "TASK.md").read_text()
    assert "This campaign lowers `cost_per_task`. Success must not fall" in task
    assert "`latency_p95` may change by <= +1" in task and "should lower `cost_per_task`" in task
    r = regrade(t.usecase, out)
    assert all(e["agrees"] for e in r["entries"][1:])
    assert "objective `cost_per_task`" in report(t.usecase, out)
    figure = (out / "trajectory.svg").read_text()
    assert "on the validation tasks: $ per task<" in figure and ">0.00100</text>" in figure
    # A cheaper harness that loses success is rejected on validation when nothing screens.
    steps = [write(priced(SEED, 0.0005), "cheaper, but echoes")]
    campaign(t, scripted(steps), tmp_path / "open", **kw, screen=False, max_candidates=1)
    row = read_ledger(tmp_path / "open")[1]
    assert row["decision"] == "reject" and row["reasons"][0].startswith("success is lower")
    with pytest.raises(ValueError, match="different objective"):
        campaign(t, scripted([]), out, trials=n, seed=start)
    with pytest.raises(ValueError, match="objective 'speed'"):
        campaign(t, scripted([]), tmp_path / "bad", objective="speed")


def test_a_latency_campaign_runs_the_base_again_next_to_each_candidate(tmp_path):
    slow = []

    def adapt(harness: Path):
        def run_tasks(tasks, trial):
            for e in adapter(harness)(tasks, trial):
                slow.extend([1] * is_candidate(harness, "001"))  # the provider, from then on
                yield replace(e, latency_s=e.latency_s * (4 if slow else 1))

        return run_tasks

    t = target(tmp_path)
    t.adapter = adapt
    start = start_at(tmp_path, priced(REVERSE, 0.001, latency=0.5))
    out, n = tmp_path / "run", {"dev": 1, "val": 1, "test": 1}
    steps = [write(priced(REVERSE, 0.001, latency=0.2), "faster")]
    campaign(t, scripted(steps), out, trials=n, objective="latency_p95", seed=start)
    row = read_ledger(out)[1]
    assert row["decision"] == "adopt" and row["reasons"][0].startswith("latency_p95 is lower")
    for split in ("dev", "val"):
        again = out / "candidates" / "001" / f"{split}-base"
        assert json.loads((again / "manifest.json").read_text())["harnesses"] == ["000"]
    assert row["eval"]["episodes"] == 2 * (6 + 8)  # the candidate and the base
    assert regrade(t.usecase, out)["entries"][1]["agrees"]


def test_the_test_tasks_are_decided_by_the_rule_of_a_release(tmp_path):
    # Reversing one of 8 test tasks is more than run noise, which is enough for a step. For a
    # release it is too little: nothing says that other tasks gain too.
    known = [*WORDS["dev"], *WORDS["val"], "stars"]
    code = f"def reply(word):\n    return word[::-1] if word in {known} else word\n"
    t, out = target(tmp_path), tmp_path / "run"
    r = campaign(t, scripted([write(code, "only the words that it knows")]), out)
    assert r["final"] == "001" and read_ledger(out)[1]["decision"] == "adopt"
    assert r["test"]["001"]["success"] == 0.375 and r["test"]["decision"] == "inconclusive"
    text = report(t.usecase, out)
    tested = text[text.index("## Test tasks") :]
    assert "inconclusive" in tested and "adopt" not in tested


def test_the_objective_is_recorded_wherever_harnesses_are_compared(tmp_path):
    t, out = target(tmp_path), tmp_path / "run"
    start = start_at(tmp_path, priced(REVERSE, 0.001, latency=0.5))
    steps = [write(priced(REVERSE, 0.001, latency=0.2), "faster")]
    kw = {"trials": ONCE, "objective": "latency_p50", "seed": start, "frontier": True}
    r = campaign(t, scripted(steps), out, **kw)
    assert read_ledger(out)[1]["delta"]["latency_p50"][0] == pytest.approx(-0.3)
    assert json.loads((out / "noise.json").read_text())["delta"]["latency_p50"][0] == 0
    assert r["test"]["001"]["latency_p50"] == 0.2
    assert r["test"]["delta"]["latency_p50"][0] == pytest.approx(-0.3)
    assert [m["test"]["latency_p50"] for m in r["frontier"]] == [0.2]


def test_the_screen_ignores_roundoff():
    from heldfixed_loop.loop import screened

    low, high = (
        {"success": s, "cost_per_task": c} for s, c in ((0.3, 0.1 + 0.2), (0.1 + 0.2, 0.3))
    )
    assert "is not above" in screened("success", high, low)
    assert "is not below" in screened("cost_per_task", high, low)
    assert screened("cost_per_task", {**low, "cost_per_task": 0.1}, high) is None


def test_a_campaign_can_start_from_another_harness(tmp_path):
    t, out = target(tmp_path), tmp_path / "run"
    start = start_at(tmp_path, REVERSE)
    campaign(t, scripted([]), out, seed=start, test=False)
    assert (out / "candidates" / "000" / "harness" / "harness.py").read_text() == REVERSE
    config = json.loads((out / "campaign.json").read_text())
    assert config["seed"] == read_ledger(out)[0]["tree"] and config["seed_dir"].endswith("start")
    assert config["objective"] == "success"
    with pytest.raises(ValueError, match="different seed"):
        campaign(t, scripted([]), out, test=False)


def test_the_frontier_keeps_every_harness_no_other_beats_on_all_three_metrics():
    from heldfixed.metrics import pareto

    from heldfixed_loop.loop import non_dominated

    def s(success, cost, latency):
        return {"success": success, "cost_per_task": cost, "latency_p95": latency}

    sums = {
        "a": s(0.9, 2.0, 3.0),
        "b": s(0.9, 1.0, 4.0),
        "c": s(0.8, 3.0, 1.0),  # beaten on success and cost by a, but the fastest
        "d": s(0.8, 3.0, 2.0),  # c is as good on all three and faster
        "e": s(0.9, 2.0, 3.0),  # the same point as a: neither beats the other
        "f": {**s(1.0, 0.5, 1.0), "unknown_cost": 1},  # cost unknown: left out
    }
    assert non_dominated(sums) == ["a", "b", "c", "e"]
    assert "c" not in pareto(sums, "cost_per_task", "success")  # two metrics drop c


def test_a_frontier_without_known_costs_is_empty(tmp_path):
    t, out = target(tmp_path), tmp_path / "run"
    start = start_at(tmp_path, REVERSE + "COST = None\n")
    result = campaign(t, scripted([]), out, seed=start, trials={"dev": 1}, frontier=True)
    assert result["finished"] and result["frontier"] == []
    assert "no harness has a known" in report(t.usecase, out)


def test_a_campaign_scores_its_frontier_on_the_test_tasks(tmp_path):
    t = target(tmp_path)
    t.usecase.gates = {"latency_p95": ("<=", 1.0)}
    start = start_at(tmp_path, priced(REVERSE, 0.002, latency=0.2))
    steps = [
        write(priced(REVERSE, 0.001, latency=0.3), "cheaper, a little slower"),
        write(priced(REVERSE, 0.0005, latency=2.0), "cheapest, past the latency bar"),
        write(priced(REVERSE, 0.001, latency=0.4), "as cheap, slower"),
        write(priced(SEED, 0.0001, latency=0.1), "cheap and fast, but echoes"),
    ]
    out, n = tmp_path / "run", {"dev": 1, "val": 1, "test": 1}
    kw = {"trials": n, "objective": "cost_per_task", "seed": start, "screen": False}
    result = campaign(t, scripted(steps), out, **kw, patience=5, frontier=True)
    rows = read_ledger(out)
    assert [r["decision"] for r in rows] == [
        "seed",
        "adopt",
        "reject",
        "inconclusive",
        "reject",
    ]
    assert [m["id"] for m in result["frontier"]] == ["000", "001", "004"]
    assert result["frontier"][2]["test"]["success"] == 0.25
    assert sorted(p.name for p in (out / "test").iterdir()) == ["000", "001", "004"]
    saved = json.loads((out / "result.json").read_text())
    assert [m["id"] for m in saved["frontier"]] == ["000", "001", "004"]
    text = report(t.usecase, out)
    assert "## The frontier" in text and "| 004 | 0.25 | $0.00010 | 0.10 | unknown |" in text
    assert (out / "frontier-cost.svg").read_text().startswith("<svg")
    assert (out / "frontier-latency.svg").read_text().startswith("<svg")
    # Without the flag the test tasks see the start and the final harness only.
    campaign(t, scripted(steps), tmp_path / "plain", **kw, patience=5)
    assert sorted(p.name for p in (tmp_path / "plain" / "test").iterdir()) == ["000", "001"]
    assert "frontier" not in json.loads((tmp_path / "plain" / "result.json").read_text())


def test_a_frontier_over_campaigns_keeps_the_rules_of_each_campaign(tmp_path):
    from heldfixed_loop.report import across

    t = target(tmp_path)
    t.usecase.gates = {"latency_p95": ("<=", 1.0)}
    start = start_at(tmp_path, priced(REVERSE, 0.002, latency=0.2))
    kw = {"trials": ONCE, "objective": "cost_per_task", "seed": start, "screen": False}
    outs = [tmp_path / name / "run" for name in ("one", "two")]  # folders of the same name
    for out, cost in zip(outs, (0.001, 0.0011), strict=True):
        steps = [
            write(priced(REVERSE, cost, latency=0.2 - cost), "cheaper and faster"),
            write(priced(REVERSE, cost / 2, latency=2.0), "past the latency bar"),
        ]
        campaign(t, scripted(steps), out, **kw)
    text, sums = across(t.usecase, outs, "val")
    first, second = map(str, outs)
    # The start is the same in both campaigns, so it is one row.
    assert [*sums] == [f"{first}/{cid}" for cid in ("000", "001", "002")] + [
        f"{second}/{cid}" for cid in ("001", "002")
    ]
    assert [line.split(" ")[1] for line in text.splitlines() if "| yes |" in line] == [
        f"{first}/001",
        f"{second}/001",
    ]
    assert [*across(t.usecase, outs[:1], "val")[1]] == ["run/000", "run/001", "run/002"]
    campaign(t, scripted([]), tmp_path / "untested", **kw, test=False)
    with pytest.raises(ValueError, match="untested has no saved runs on test"):
        across(t.usecase, [*outs, tmp_path / "untested"])


def test_a_figure_without_a_known_value_is_left_out_of_the_report(tmp_path, capsys):
    def one_unknown(harness: Path):
        def run_tasks(tasks, trial):
            for e in adapter(harness)(tasks, trial):
                yield replace(e, cost_usd=None) if e.task_id == "stars" else e

        return run_tasks

    t, out = target(tmp_path), tmp_path / "run"
    t.adapter = one_unknown
    start = start_at(tmp_path, REVERSE)
    r = campaign(t, scripted([]), out, trials=ONCE, seed=start, frontier=True)
    assert [m["id"] for m in r["frontier"]] == ["000"]
    text = report(t.usecase, out)
    assert "(frontier-latency.svg)" in text and "(frontier-cost.svg)" not in text
    assert (out / "frontier-latency.svg").exists() and not (out / "frontier-cost.svg").exists()


def test_a_campaign_keeps_its_choice_about_the_frontier(tmp_path):
    t, out = target(tmp_path), tmp_path / "run"
    campaign(t, scripted([]), out, trials=ONCE)
    with pytest.raises(ValueError, match="different frontier"):
        campaign(t, scripted([]), out, trials=ONCE, frontier=True)


def test_the_frontier_command_reads_the_saved_sql_campaigns(tmp_path, capsys):
    campaigns = Path(__file__).parents[1] / "examples" / "sql_desk" / "campaigns"
    folders = [str(campaigns / c) for c in ("run-1", "run-2", "no-feedback-1", "no-feedback-2")]
    main(["frontier", "examples.sql_desk.target:TARGET", *folders, "--out", str(tmp_path)])
    lines = capsys.readouterr().out.splitlines()
    assert [line.split(" | ")[0] for line in lines[2:]] == [
        "| run-1/000",
        "| run-1/002",
        "| run-2/001",
    ]
    assert all(line.endswith("| yes |") for line in lines[2:])
    assert (tmp_path / "frontier-cost.svg").exists() and (
        tmp_path / "frontier-latency.svg"
    ).exists()
    with pytest.raises(SystemExit, match="not comparable: frozen differs"):
        other = tmp_path / "other"
        import shutil

        shutil.copytree(campaigns / "run-2", other)
        manifest = other / "test" / "001" / "manifest.json"
        data = json.loads(manifest.read_text())
        data["frozen"]["model"] = "another"
        manifest.write_text(json.dumps(data))
        main(["frontier", "examples.sql_desk.target:TARGET", folders[0], str(other)])


# -- before the first run, and after an interruption -----------------------------------------


@pytest.mark.parametrize(
    ("settings", "message"),
    [
        ({"level": 95}, "level"),
        ({"max_usd": float("nan")}, "max_usd"),
        ({"max_usd": -1.0}, "max_usd"),
        ({"trials": {"dev": 0}}, "trials"),
        ({"trials": {"val": 2.5}}, "trials"),
        ({"trials": {"prod": 3}}, "'prod'"),
        ({"objective": "speed"}, "'speed'"),
        ({"max_candidates": -1}, "max_candidates"),
        ({"max_candidates": 2.5}, "max_candidates"),
        ({"patience": "3"}, "patience"),
    ],
)
def test_a_wrong_setting_is_refused_before_anything_runs(tmp_path, settings, message):
    with pytest.raises(ValueError, match=message):
        campaign(target(tmp_path), scripted([]), tmp_path / "run", **settings)
    assert not (tmp_path / "run").exists()


def test_an_objective_that_no_step_can_compare_is_refused(tmp_path):
    t = target(tmp_path)
    t.usecase.guardrails = {"cost_per_success": ("<=", 1.0)}
    with pytest.raises(ValueError, match="objective 'cost_per_success'"):
        campaign(t, scripted([]), tmp_path / "run", objective="cost_per_success")
    assert not (tmp_path / "run").exists()


def test_a_campaign_refuses_a_validation_split_that_can_keep_no_change(tmp_path):
    t = target(tmp_path)
    t.usecase.tasks = [
        task if task.split != "val" or task.id in ("radar", "civic") else replace(task, cluster="c")
        for task in t.usecase.tasks
    ]
    with pytest.raises(ValueError, match=r"split 'val' has 3 independent tasks.*at least 6"):
        campaign(t, scripted([]), tmp_path / "run")
    assert not (tmp_path / "run").exists()


def test_a_campaign_refuses_tasks_that_make_its_result_wrong(tmp_path):
    t = target(tmp_path)
    t.usecase.tasks.append(Task("stone again", "stone", (says("^enots$"),), split="test"))
    with pytest.raises(ValueError, match=r"more than one split.*stone again"):
        campaign(t, scripted([]), tmp_path / "run")
    assert not (tmp_path / "run").exists()


def test_a_spending_limit_needs_an_adapter_that_reports_costs(tmp_path):
    # Without a known cost the runs would be free, and the limit would never stop them.
    t, out = target(tmp_path), tmp_path / "run"
    start = start_at(tmp_path, SEED + "COST = None\n")
    kw = {"trials": ONCE, "seed": start, "test": False}
    with pytest.raises(ValueError, match=r"max_usd cannot limit .* cost_usd"):
        campaign(t, scripted([]), out, **kw, max_usd=5.0)
    assert not (out / "candidates/000/val").exists()  # it stops before it has paid for these
    assert campaign(t, scripted([]), out, **kw)["finished"]
    with pytest.raises(ValueError, match="max_usd cannot limit"):  # a limit that comes later
        campaign(t, scripted([]), out, **kw, max_usd=5.0)
    (start / "harness.py").write_text(SEED + "COST = 0.0\n")  # a model of your own
    assert campaign(t, scripted([]), tmp_path / "free", **kw, max_usd=5.0)["finished"]


def test_another_improver_may_take_over_before_the_first_candidate(tmp_path):
    # A wrong name of a model must not cost the runs of the start twice.
    t, out = target(tmp_path), tmp_path / "run"
    assert not campaign(t, command(["false"]), out, trials=ONCE)["finished"]
    r = campaign(t, scripted([write(REVERSE, "reverse")]), out, trials=ONCE, test=False)
    assert r["final"] == "001"
    assert json.loads((out / "campaign.json").read_text())["improver"] == {"kind": "scripted"}
    with pytest.raises(ValueError, match="different improver"):
        campaign(t, command(["true"]), out, trials=ONCE)


def test_the_improver_of_a_campaign_that_has_ended_stays_on_record(tmp_path):
    t, out = target(tmp_path), tmp_path / "run"
    assert campaign(t, scripted([]), out, trials=ONCE)["finished"]  # without any candidate
    with pytest.raises(ValueError, match="different improver"):
        campaign(t, command(["true"]), out, trials=ONCE)


def test_an_interrupted_split_continues_with_the_missing_tasks(tmp_path):
    asked = []

    def interrupted_once(harness: Path):
        def run_tasks(tasks, trial):
            for e in adapter(harness)(tasks, trial):
                asked.append(e.task_id)
                if len(asked) == 4:
                    raise KeyboardInterrupt
                yield e

        return run_tasks

    t, out = target(tmp_path), tmp_path / "run"
    t.adapter = interrupted_once
    kw = {"trials": {"dev": 1, "val": 1, "test": 1}, "test": False, "noise": False}
    with pytest.raises(KeyboardInterrupt):
        campaign(t, scripted([]), out, **kw)
    campaign(t, scripted([]), out, **kw)
    # Only the task whose run was lost ran twice.
    assert sorted(asked) == sorted([*WORDS["dev"], *WORDS["val"], WORDS["dev"][3]])
    assert read_ledger(out)[0]["eval"]["episodes"] == 14


def test_a_running_campaign_can_be_reported(tmp_path):
    def interrupted(harness: Path):
        def run_tasks(tasks, trial):
            for i, e in enumerate(adapter(harness)(tasks, trial)):
                if trial == 1 and i == 3:  # in the second sample of the noise check
                    raise KeyboardInterrupt
                yield e

        return run_tasks

    t, out = target(tmp_path), tmp_path / "run"
    t.adapter = interrupted
    with pytest.raises(KeyboardInterrupt):
        campaign(t, scripted([]), out, trials={"dev": 1, "val": 1, "test": 1})
    text = report(t.usecase, out)
    assert "| 000 |" in text and "Noise check" not in text


def test_a_campaign_is_finished_by_the_version_that_started_it(tmp_path):
    out, kw = tmp_path / "run", {"trials": {"dev": 1, "val": 1, "test": 1}, "test": False}
    campaign(target(tmp_path), scripted([]), out, **kw)
    config = json.loads((out / "campaign.json").read_text())
    assert "heldfixed-loop " in config["version"] and "heldfixed " in config["version"]
    (out / "campaign.json").write_text(json.dumps(config | {"version": "heldfixed-loop 0.1"}))
    with pytest.raises(ValueError, match="different version"):
        campaign(target(tmp_path), scripted([]), out, **kw)
    del config["version"]  # a campaign of harness-loop, the former name
    (out / "campaign.json").write_text(json.dumps(config))
    with pytest.raises(ValueError, match="different version"):
        campaign(target(tmp_path), scripted([]), out, **kw)


# -- what a harness writes while it runs ------------------------------------------------------


def logging(harness: Path):
    """The adapter of a harness that keeps a log in its own folder."""

    def run_tasks(tasks, trial):
        for e in adapter(harness)(tasks, trial):
            with open(harness / "log.txt", "a") as log:
                log.write(e.task_id + "\n")
            yield e

    return run_tasks


ONCE = {"dev": 1, "val": 1, "test": 1}


def test_the_files_that_a_harness_writes_stay_out_of_the_campaign(tmp_path):
    t, seen = target(tmp_path), []
    t.adapter = logging

    def look(workspace: Path) -> Proposal:
        seen.append(sorted(files(workspace / "harness")))
        return Proposal(note=write(REVERSE, "reverse")(workspace / "harness"))

    first = campaign(t, look, tmp_path / "first", trials=ONCE)
    kept = tmp_path / "first" / "candidates" / first["final"] / "harness"
    campaign(t, look, tmp_path / "second", trials=ONCE, seed=kept, max_candidates=1)
    assert seen == [["harness.py"]] and sorted(files(kept)) == ["harness.py"]
    assert not [*tmp_path.rglob("log.txt")]


def test_every_trial_gets_a_new_copy_of_the_harness(tmp_path):
    # Otherwise a harness that saves its answers is free from the second trial on.
    t, found = target(tmp_path), []

    def adapt(harness: Path):
        def run_tasks(tasks, trial):
            found.append((trial, *files(harness)))
            yield from logging(harness)(tasks, trial)

        return run_tasks

    t.adapter = adapt
    campaign(t, scripted([]), tmp_path / "run", trials={"dev": 3}, test=False)
    assert {trial for trial, *_ in found} >= {0, 1, 2}
    assert {tuple(names) for _, *names in found} == {("harness.py",)}


def test_the_improver_is_not_told_where_the_campaign_is(tmp_path):
    # The validation runs are in that folder, and an improver may be able to read any file.
    t, out, seen = target(tmp_path), tmp_path / "run", []

    def adapt(harness: Path):
        def run_tasks(tasks, trial):
            for e in adapter(harness)(tasks, trial):
                e.error = f'File "{harness / "harness.py"}", line 2: KeyError'
                e.extra = {"trace": [str(harness)]}
                yield e if e.task_id == "stone" else replace(e, error=None)

        return run_tasks

    def look(workspace: Path) -> Proposal:
        seen.append("".join((workspace / p).read_text() for p in files(workspace)))
        return Proposal(note=write(REVERSE, "reverse")(workspace / "harness"))

    t.adapter = adapt
    campaign(t, look, out, trials=ONCE, test=False)
    assert 'harness.py", line 2: KeyError' in seen[0] and str(out) not in seen[0]


def test_an_interrupted_start_continues_when_the_harness_writes_files(tmp_path):
    t, out = target(tmp_path), tmp_path / "run"
    stop = interrupted("000", "val")
    t.adapter = lambda harness: (
        lambda tasks, trial: [
            *logging(harness)(tasks, trial),
            *(stop(harness)(tasks, trial) if tasks[0].split == "val" else ()),
        ]
    )
    with pytest.raises(KeyboardInterrupt):
        campaign(t, scripted([]), out, trials=ONCE)
    t.adapter = logging
    assert campaign(t, scripted([]), out, trials=ONCE)["finished"]


def test_a_starting_harness_may_hold_links(tmp_path):
    t, out = target(tmp_path), tmp_path / "run"
    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / "prompt.txt").write_text("Reverse it.")
    (t.seed / "prompts").symlink_to(shared)
    (t.seed / "one.txt").symlink_to(shared / "prompt.txt")
    (t.seed / "broken").symlink_to(tmp_path / "nowhere")
    assert campaign(t, scripted([write(REVERSE, "r")]), out, trials=ONCE)["final"] == "001"
    assert sorted(files(out / "candidates/001/harness")) == [
        "harness.py",
        "one.txt",
        "prompts/prompt.txt",
    ]
    assert not (out / "candidates/001/harness/prompts").is_symlink()


def test_a_reply_that_is_no_valid_unicode_reaches_the_improver(tmp_path):
    def cut_emoji(harness: Path):
        def run_tasks(tasks, trial):
            for e in adapter(harness)(tasks, trial):
                e.reply += "\ud83d"  # half of an emoji, as a cut stream leaves it
                yield e

        return run_tasks

    t, out = target(tmp_path), tmp_path / "run"
    t.adapter = cut_emoji
    note = "it answers \ud83d"
    campaign(t, scripted([write(REVERSE, note)]), out, trials=ONCE, max_candidates=1, test=False)
    assert read_ledger(out)[1]["note"] == note


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"seed": Path("nowhere")}, "no files in the starting harness"),
        ({"reference": Path("nowhere")}, "the reference nowhere is not a folder"),
        ({"frozen": {"environment": "test"}}, "frozen must name the model"),
        ({"frozen": {"model": "none", "code": Path("x")}}, "PosixPath is not JSON"),
        ({"adapter": None, "validate": no_slices}, "validate refuses the starting harness"),
    ],
)
def test_a_target_that_cannot_work_is_refused_before_anything_is_written(tmp_path, change, message):
    t, out = target(tmp_path), tmp_path / "run"
    if "validate" in change:
        (t.seed / "harness.py").write_text(REVERSE)
    with pytest.raises(ValueError, match=message):
        campaign(replace(t, **change), scripted([]), out, trials=ONCE)
    assert not out.exists()


def test_a_campaign_inside_a_folder_that_it_copies_is_refused(tmp_path):
    t = target(tmp_path)
    with pytest.raises(ValueError, match="inside the starting harness"):
        campaign(t, scripted([]), t.seed / "runs" / "1", trials=ONCE)
    assert [*files(t.seed)] == ["harness.py"]
    # The improver would read the validation runs there.
    t.reference = tmp_path / "project"
    t.reference.mkdir()
    with pytest.raises(ValueError, match="inside the reference"):
        campaign(t, scripted([]), t.reference / "runs" / "1", trials=ONCE)
    assert [*files(t.reference)] == []


def test_the_test_tasks_stay_unscored_when_the_same_campaign_asks_for_no_test(tmp_path):
    t, out = target(tmp_path), tmp_path / "run"
    t.adapter = interrupted("000", "test")
    with pytest.raises(KeyboardInterrupt):
        campaign(t, scripted([]), out, trials=ONCE)
    t.adapter = adapter
    r = campaign(t, scripted([]), out, trials=ONCE, test=False)
    assert r["finished"] and "test" not in r and not (out / "result.json").exists()
    assert saved_runs(out / "test/000") == []
    assert "test" in campaign(t, scripted([]), out, trials=ONCE)


def test_an_error_keeps_its_slashes_when_the_current_folder_is_the_root(monkeypatch):
    monkeypatch.chdir("/")
    assert scrub("HTTP 404 from https://api.example.com/v1") == (
        "HTTP 404 from https://api.example.com/v1"
    )


# -- when the provider breaks runs ------------------------------------------------------------


def refused(task_id: str) -> Episode:
    return Episode(task_id, status="error", error="HTTP 503", infra_error=True)


def gave_up(task_id: str) -> Episode:
    """What an adapter returns that cannot tell an outage from a harness that fails."""
    return Episode(task_id, error="exit code 1: HTTP 503")


def raised(task_id: str) -> Episode:
    raise ConnectionError("HTTP 503")


def flaky(broken, answer=refused):
    """The adapter, with a provider that refuses a run when ``broken(harness, task, trial)``."""

    def adapt(harness: Path):
        def run_tasks(tasks, trial):
            for task, e in zip(tasks, adapter(harness)(tasks, trial), strict=True):
                yield answer(task.id) if broken(harness, task, trial) else e

        return run_tasks

    return adapt


@pytest.mark.filterwarnings("ignore:harness '00")
@pytest.mark.parametrize("answer", [refused, gave_up, raised])
@pytest.mark.parametrize("infra", ["fail", "drop"])
@pytest.mark.parametrize("since", ["000 dev", "000 val", "001 dev", "001 val", "000 test"])
def test_an_outage_stops_the_campaign_and_the_same_call_continues_it(
    tmp_path, slept, answer, infra, since
):
    provider, asked, (cid, split) = {"down": False, "back": False}, [], since.split()

    def broken(harness, task, trial):
        if is_candidate(harness, cid) and task.split == split:
            provider["down"] = True
        return provider["down"] and not provider["back"]

    def paid(workspace: Path) -> Proposal:
        asked.append(1)
        return Proposal(write(REVERSE, "reverse")(workspace / "harness"), cost_usd=1.0)

    t, out = target(tmp_path), tmp_path / "run"
    t.usecase, t.adapter = usecase(infra=infra), flaky(broken, answer)
    r = campaign(t, paid, out, trials=ONCE)
    assert not r["finished"] and "test" not in r and not (out / "result.json").exists()
    assert f"of candidate {cid} on {split}" in r["stopped"] and "HTTP 503" in r["stopped"]
    assert slept == ([] if since == "000 dev" else [10, 60, 600])  # it waits for the provider
    provider["back"] = True
    r = campaign(t, paid, out, trials=ONCE)
    assert r["finished"] and r["final"] == "001" and len(asked) == 1
    assert r["test"]["000"]["success"] == 0.25 and r["test"]["001"]["success"] == 1.0
    assert regrade(t.usecase, out)["final"] == "001"


def test_an_outage_that_begins_inside_a_set_of_runs_is_no_failure_of_the_harness(tmp_path, slept):
    asked = []

    def broken(harness, task, trial):
        if is_candidate(harness, "001"):
            asked.append(task.id)
        return len(asked) > 3 and not slept  # it is over after the first pause

    t, out = target(tmp_path), tmp_path / "run"
    t.adapter = flaky(broken, gave_up)
    r = campaign(t, scripted([write(REVERSE, "reverse")]), out, trials=ONCE)
    assert r["final"] == "001" and slept == [10]
    assert read_ledger(out)[1]["dev"]["success"] == 1
    assert asked[:9] == [*WORDS["dev"], *WORDS["dev"][3:]]  # what had ended did not run again


def test_runs_that_nobody_has_judged_yet_run_again_after_an_interruption(tmp_path):
    # Ctrl-C, while the starting harness shows that the provider is down.
    state = {"down": False, "back": False}

    def adapt(harness: Path):
        def run_tasks(tasks, trial):
            for e in adapter(harness)(tasks, trial):
                state["down"] |= is_candidate(harness, "001")
                down = state["down"] and not state["back"]
                if down and not is_candidate(harness, "001"):
                    raise KeyboardInterrupt
                yield gave_up(e.task_id) if down else e

        return run_tasks

    t, out = target(tmp_path), tmp_path / "run"
    t.adapter = adapt
    with pytest.raises(KeyboardInterrupt):
        campaign(t, scripted([write(REVERSE, "reverse")]), out, trials=ONCE)
    state["back"] = True
    campaign(t, scripted([write(REVERSE, "reverse")]), out, trials=ONCE)
    assert read_ledger(out)[1]["dev"]["success"] == 1


def test_the_start_must_run_every_lost_task_before_a_candidate_has_failed_them(tmp_path, slept):
    # The provider refuses the start one task of six, so it does not work yet.
    down = []

    def broken(harness, task, trial):
        candidate = is_candidate(harness, "001")
        down.extend([1] * candidate)
        return candidate or (bool(down) and task.id == "table")

    t, out = target(tmp_path), tmp_path / "run"
    t.adapter = flaky(broken)
    r = campaign(t, scripted([write(REVERSE, "reverse")]), out, trials=ONCE)
    assert not r["finished"] and len(read_ledger(out)) == 1 and slept == [10, 60, 600]


def test_a_saved_reply_does_not_show_that_the_provider_works(tmp_path, slept):
    saved, down = {}, []

    def adapt(harness: Path):
        code = (harness / "harness.py").read_text()

        def run_tasks(tasks, trial):
            for e in adapter(harness)(tasks, trial):
                down.extend([1] * is_candidate(harness, "001"))
                key = code, e.task_id, trial
                yield saved.get(key, refused(e.task_id)) if down else saved.setdefault(key, e)

        return run_tasks

    t, out = target(tmp_path), tmp_path / "run"
    t.adapter = adapt
    r = campaign(t, scripted([write(REVERSE, "reverse")]), out, trials=ONCE)
    assert not r["finished"] and len(read_ledger(out)) == 1


def test_a_harness_that_the_provider_always_refuses_has_failed(tmp_path, slept):
    t, out = target(tmp_path), tmp_path / "run"
    t.adapter = flaky(lambda harness, task, trial: is_candidate(harness, "001"))
    r = campaign(t, scripted([write(REVERSE, "too long a prompt")]), out, trials=ONCE)
    assert r["finished"] and read_ledger(out)[1]["dev"]["success"] == 0 and slept == [10]
    assert "base's 0.33; runs that broke and were repeated: 12 |" in report(t.usecase, out)


def test_a_run_that_breaks_a_few_times_is_repeated_until_it_ends(tmp_path, slept):
    asked = []

    def broken(harness, task, trial):
        if task.id in ("paper", "plant"):
            asked.append(task.id)
        return asked.count(task.id) in {"paper": (1,), "plant": (1, 2, 3)}.get(task.id, ())

    # With a lost run the latency of the start is unknown, and the guardrail would block
    # every candidate.
    t, out = target(tmp_path), tmp_path / "run"
    t.usecase = usecase(guardrails={"latency_p95": ("<=", 1.0)})
    t.adapter = flaky(broken)
    r = campaign(t, scripted([write(REVERSE, "reverse")]), out, trials=ONCE, noise=False)
    assert r["finished"] and r["final"] == "001"
    # The third try of one run follows a run of the start that ends, so the fourth needs no pause.
    assert slept == [10, 60]
    assert not any(e["infra_error"] for e in saved_runs(out / "candidates/000/val"))
    assert "the starting harness; runs that broke and were repeated: 4 |" in report(t.usecase, out)


def saved_runs(folder: Path) -> list[dict]:
    return [*map(json.loads, (folder / "episodes.jsonl").read_text().splitlines())]


BROKEN_CODE = "def reply(word)\n    return word\n"


@pytest.mark.filterwarnings("ignore:harness '001'")
@pytest.mark.parametrize("infra", ["fail", "drop"])
@pytest.mark.parametrize("eager", [False, True])
def test_a_candidate_that_does_not_load_fails_and_the_campaign_goes_on(tmp_path, infra, eager):
    def loads_first(harness: Path):
        compile((harness / "harness.py").read_text(), "harness.py", "exec")
        return adapter(harness)

    t, out = target(tmp_path), tmp_path / "run"
    t.usecase = usecase(infra=infra)
    t.adapter = loads_first if eager else adapter
    steps = [write(BROKEN_CODE, "a missing colon"), write(REVERSE, "reverse")]
    r = campaign(t, scripted(steps), out, trials=ONCE)
    rows = read_ledger(out)
    assert [row["decision"] for row in rows] == ["seed", "screened", "adopt"] and r["finished"]
    assert rows[1]["dev"]["success"] == 0
    runs = saved_runs(out / "candidates/001/dev")
    assert all("SyntaxError" in e["error"] and not e["infra_error"] for e in runs)
    assert regrade(t.usecase, out)["entries"][1]["agrees"]


@pytest.mark.filterwarnings("ignore:harness '001'")
@pytest.mark.parametrize(
    ("result", "error"),
    [("return 5", "reply is 5; use text"), ("raise SystemExit('no reply')", "SystemExit")],
)
def test_a_candidate_that_returns_no_text_or_exits_has_failed(tmp_path, result, error):
    t, out = target(tmp_path), tmp_path / "run"
    steps = [write(f"def reply(word):\n    {result}\n", "x"), write(REVERSE, "reverse")]
    campaign(t, scripted(steps), out, trials=ONCE)
    assert [row["decision"] for row in read_ledger(out)] == ["seed", "screened", "adopt"]
    assert all(error in e["error"] for e in saved_runs(out / "candidates/001/dev"))


def test_a_reason_with_a_bar_stays_in_its_cell(tmp_path):
    t, out = target(tmp_path), tmp_path / "run"
    t.validate = lambda harness: (
        ["it runs a | b"] * (REVERSE in (harness / "harness.py").read_text())
    )
    campaign(t, scripted([write(REVERSE, "reverse")]), out, trials=ONCE)
    assert r"| it runs a \| b |" in report(t.usecase, out)


def test_a_candidate_that_exits_when_validate_loads_it_is_invalid(tmp_path):
    def loads(harness: Path) -> list[str]:
        exec((harness / "harness.py").read_text(), {})
        return []

    steps = [write("raise SystemExit('usage: harness.py WORD')\n", "no guard for main()")]
    t, out = target(tmp_path, validate=loads), tmp_path / "run"
    campaign(t, scripted(steps), out, trials=ONCE, test=False)
    assert read_ledger(out)[1]["decision"] == "invalid"
    assert "usage: harness.py WORD" in read_ledger(out)[1]["reasons"][0]


def test_an_adapter_that_returns_nothing_is_an_error_and_no_failed_run(tmp_path):
    t = target(tmp_path)
    t.adapter = lambda harness: lambda tasks, trial: None
    with pytest.raises(TypeError, match="returned None, not its episodes"):
        campaign(t, scripted([]), tmp_path / "run", trials=ONCE)


@pytest.mark.filterwarnings("ignore:harness '00")
def test_a_harness_that_raises_now_and_then_gets_no_second_try(tmp_path, slept):
    # Repeated until they end, these runs would look like those of a harness that never raises.
    tried, seen = set(), []

    def crash_once(harness: Path):
        def run_tasks(tasks, trial):
            for e in adapter(harness)(tasks, trial):
                run = is_candidate(harness, "001"), e.task_id, trial
                if e.task_id in ("stone", "river") and run not in tried:
                    tried.add(run)
                    raise KeyError("answer")
                yield e

        return run_tasks

    def improver(workspace: Path) -> Proposal:
        seen.append((workspace / "feedback" / "dev.md").read_text())
        return Proposal(note=write(REVERSE, "reverse")(workspace / "harness"))

    t, out = target(tmp_path), tmp_path / "run"
    t.adapter = crash_once
    campaign(t, improver, out, trials=ONCE, max_candidates=1)
    assert "KeyError('answer')" in seen[0] and slept == []
    assert read_ledger(out)[1]["dev"]["success"] == pytest.approx(4 / 6)


@pytest.mark.filterwarnings("ignore:harness '00")
def test_a_harness_that_raises_on_one_task_has_failed_it(tmp_path, slept):
    crash = "    if word in ('table', 'plant'):\n        raise KeyError(word)\n"
    start = SEED.replace("    return", crash + "    return")
    t, out, seen = target(tmp_path), tmp_path / "run", []
    (t.seed / "harness.py").write_text(start)

    def improver(workspace: Path) -> Proposal:
        seen.append((workspace / "feedback" / "dev.md").read_text())
        code = start.replace("return word", "return word[::-1]") if len(seen) == 1 else REVERSE
        return Proposal(write(code, "")(workspace / "harness"), cost_usd=0.0)

    r = campaign(t, improver, out, trials={"dev": 1, "val": 5, "test": 1}, test=False)
    assert "KeyError('table')" in seen[0]
    assert [row["decision"] for row in read_ledger(out)] == ["seed", "adopt", "adopt"]
    assert r["final"] == "002" and slept == []


def test_a_starting_harness_that_never_runs_stops_the_campaign_at_once(tmp_path, slept):
    t, out = target(tmp_path), tmp_path / "run"
    (t.seed / "harness.py").write_text(BROKEN_CODE)
    with pytest.warns(UserWarning, match="SyntaxError"):
        r = campaign(t, scripted([]), out, trials=ONCE)
    assert not r["finished"] and "SyntaxError" in r["stopped"] and slept == []


def test_a_campaign_refuses_a_guardrail_that_its_start_has_no_value_for(tmp_path):
    # No run of the start passes, so nothing can be compared with its cost per success.
    t, out = target(tmp_path), tmp_path / "run"
    t.usecase = usecase(guardrails={"cost_per_success": ("<=", 1.0)})
    start = start_at(tmp_path, "def reply(word):\n    return ''\n")
    with pytest.raises(ValueError, match="cost_per_success is unknown for the starting harness"):
        campaign(t, scripted([write(REVERSE, "reverse")]), out, trials=ONCE, seed=start)


@pytest.mark.parametrize("rule", ["objective", "guardrails", "gates"])
def test_a_campaign_refuses_a_rule_on_a_metric_that_the_runs_do_not_hold(tmp_path, rule):
    bound = {"cost_per_task": ("<=", 1.0)}
    t, out = target(tmp_path), tmp_path / "run"
    t.usecase = usecase(**({rule: bound} if rule != "objective" else {}))
    start = start_at(tmp_path, REVERSE + "COST = None\n")
    objective = "cost_per_task" if rule == "objective" else "success"
    with pytest.raises(ValueError, match="cost_per_task is unknown for the starting harness"):
        campaign(t, scripted([]), out, trials=ONCE, seed=start, objective=objective)
    assert not (out / "candidates/000/val").exists()  # nothing was paid for in vain
