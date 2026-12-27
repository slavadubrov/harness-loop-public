"""The command line, on a target that is a file next to the campaign."""

import shlex
import sys

import pytest
from test_loop import REVERSE, target, write

from heldfixed_loop import campaign, scripted
from heldfixed_loop.cli import main

TARGET = """
import sys
from pathlib import Path

sys.path.insert(0, {tests!r})
from test_loop import target

TARGET = target(Path(__file__).parent)
NOT_A_TARGET = 1
"""
ONCE = "--trials=dev=1,val=1,test=1"


@pytest.fixture(autouse=True)
def folder(tmp_path, monkeypatch, request):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "path", [*sys.path])
    monkeypatch.delitem(sys.modules, "word_target", raising=False)
    (tmp_path / "word_target.py").write_text(TARGET.format(tests=str(request.path.parent)))
    return tmp_path


def reverser() -> str:
    """A command with a quoted argument, as a person types it."""
    code = "open('harness/harness.py', 'w').write('def reply(word): return word[::-1]')"
    return shlex.join([sys.executable, "-c", code])


def test_run_show_and_report(folder, capsys):
    assert main(["run", "word_target:TARGET", "out", "--improver", reverser(), ONCE]) == 0
    printed = capsys.readouterr().out
    assert "Stopped: no development task fails. Final harness: candidate 001." in printed
    assert "# Campaign on reverse" in printed and (folder / "out" / "REPORT.md").exists()
    assert main(["show", "out"]) == 0
    assert "001  adopted" in capsys.readouterr().out
    assert main(["show", "out", "001"]) == 0
    assert "+def reply(word): return word[::-1]" in capsys.readouterr().out
    (folder / "out" / "REPORT.md").unlink()
    assert main(["report", "word_target:TARGET", "out"]) == 0
    assert (folder / "out" / "REPORT.md").exists()


def test_a_note_may_hold_half_an_emoji(folder, capsys):
    steps, n = [write(REVERSE, "half \ud83d of an emoji")], {"dev": 1, "val": 1, "test": 1}
    campaign(target(folder), scripted(steps), folder / "out", trials=n)
    for argv in (["show", "out"], ["show", "out", "001"], ["report", "word_target:TARGET", "out"]):
        assert main(argv) == 0
        assert "half \\ud83d of an emoji" in capsys.readouterr().out


def test_run_exits_with_1_when_a_failure_stopped_the_campaign(folder, capsys):
    failing = shlex.join([sys.executable, "-c", "raise SystemExit('no credits left')"])
    assert main(["run", "word_target:TARGET", "out", "--improver", failing, ONCE]) == 1
    assert "no credits left" in capsys.readouterr().out
    assert not (folder / "out" / "result.json").exists()


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["report", "word_target:TARGET", "nowhere"], "nowhere"),
        (["show", "nowhere"], "nowhere"),
        (["show", "nowhere", "001"], "nowhere"),
        (["frontier", "word_target:TARGET", "nowhere"], "nowhere"),
        (["report", "word_target:MISSING", "out"], "MISSING"),
        (["report", "no_such_module:TARGET", "out"], "no_such_module"),
        (["report", "word_target:NOT_A_TARGET", "out"], "is not a Target"),
        (["report", "./word_target.py", "out"], "write module:NAME"),
        (["run", "word_target:TARGET", "out", "--improver", "true", "--level", "95"], "level"),
        (["run", "word_target:TARGET", "out", "--improver", "no-such-agent"], "no-such-agent"),
        (["run", "word_target:TARGET", "out", "--improver", ""], "the improver's command is empty"),
    ],
)
def test_an_error_is_one_line(argv, message):
    with pytest.raises(SystemExit) as stop:
        main(argv)
    text = str(stop.value.code)
    assert text.startswith("heldfixed-loop: ") and message in text and "\n" not in text


def test_a_wrong_option_names_itself(capsys):
    for wrong in ("dev", "dev=x", "dev=1=2"):
        with pytest.raises(SystemExit) as stop:
            main(["run", "word_target:TARGET", "out", "--trials", wrong])
        assert stop.value.code == 2 and "--trials" in capsys.readouterr().err


def test_the_version(capsys):
    with pytest.raises(SystemExit) as stop:
        main(["--version"])
    assert stop.value.code == 0 and capsys.readouterr().out.startswith("heldfixed-loop ")


def test_run_passes_its_options_on(folder, monkeypatch):
    import heldfixed_loop.cli as cli

    got = {}
    monkeypatch.setattr(
        cli,
        "campaign",
        lambda *a, **kw: got.update(kw) or {"finished": 1, "stopped": "", "final": ""},
    )
    monkeypatch.setattr(cli, "report", lambda usecase, out: "")
    argv = ["run", "word_target:TARGET", "out", "--improver", "true"]
    main([*argv, "--seed", "seed", "--objective", "cost_per_task", "--frontier", "--max-usd", "3"])
    assert got["objective"] == "cost_per_task" and str(got["seed"]) == "seed" and got["frontier"]
    assert got["max_usd"] == 3 and got["trials"] is None and got["screen"] and got["test"]
    main([*argv, "--no-screen", "--no-test", "--trials", "dev=2,val=3"])
    assert got["objective"] == "success" and got["seed"] is None and not got["frontier"]
    assert got["trials"] == {"dev": 2, "val": 3} and not got["screen"] and not got["test"]


def test_the_improver_can_be_chosen(folder, monkeypatch):
    import heldfixed_loop.cli as cli

    chosen = []
    for name in ("claude_code", "openai_agent", "command"):
        monkeypatch.setattr(
            cli, name, lambda *args, _name=name, **kw: chosen.append((_name, *args, kw))
        )
    monkeypatch.setattr(
        cli, "campaign", lambda *a, **kw: {"finished": 1, "stopped": "", "final": ""}
    )
    monkeypatch.setattr(cli, "report", lambda usecase, out: "")
    argv = ["run", "word_target:TARGET", "out"]
    main(argv)
    main([*argv, "--model", "gpt-6.1-terra", "--reasoning-effort", "high"])
    main([*argv, "--backend", "claude", "--step-budget-usd", "0.5"])
    main([*argv, "--improver", "my-agent --note 'two words'"])
    assert chosen == [
        ("openai_agent", "gpt-6.2-sol", {"reasoning_effort": "medium", "budget_usd": 1.5}),
        ("openai_agent", "gpt-6.1-terra", {"reasoning_effort": "high", "budget_usd": 1.5}),
        ("claude_code", "sonnet", {"budget_usd": 0.5}),
        ("command", ["my-agent", "--note", "two words"], {}),
    ]


def test_run_says_why_the_start_could_not_be_scored(folder, capsys):
    (folder / "word_target.py").write_text(
        (folder / "word_target.py").read_text() + "TARGET.adapter = lambda harness: 1 / 0\n"
    )
    with pytest.warns(UserWarning, match="ZeroDivisionError"):
        assert main(["run", "word_target:TARGET", "out", "--improver", "true", ONCE]) == 1
    printed = capsys.readouterr().out
    assert "ZeroDivisionError" in printed and "run the campaign again" in printed
    assert "# Campaign" not in printed  # there is nothing to report yet


def test_an_interrupted_run_says_how_to_go_on(folder):
    (folder / "word_target.py").write_text(
        (folder / "word_target.py").read_text()
        + "def stop(harness):\n    raise KeyboardInterrupt\nTARGET.adapter = stop\n"
    )
    with pytest.raises(SystemExit) as stop:
        main(["run", "word_target:TARGET", "out", "--improver", "true", ONCE])
    assert stop.value.code == "heldfixed-loop: interrupted; the same command continues the campaign"
