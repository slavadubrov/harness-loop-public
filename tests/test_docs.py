"""The README and the guide show code that runs and commands that exist."""

import inspect
import os
import re
import shlex
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_loop import usecase

import heldfixed_loop
from heldfixed_loop.cli import _improver, _parser

ROOT = Path(__file__).parents[1]
DOCUMENTS = ["README.md", "docs/guide.md"]


@pytest.fixture(autouse=True)
def improvers(tmp_path, monkeypatch):
    """An improver looks for its program or its key at once. A machine that runs tests has none."""
    program = tmp_path / "bin" / "claude"
    program.parent.mkdir()
    program.touch(0o755)
    monkeypatch.setenv("PATH", str(program.parent), prepend=os.pathsep)
    monkeypatch.setenv("OPENAI_API_KEY", "none")


def blocks(name, language):
    found = re.findall(rf"```{language}\n(.*?)```", (ROOT / name).read_text("utf-8"), flags=re.S)
    assert found
    return "\n".join(found)


@pytest.mark.parametrize("name", DOCUMENTS)
def test_the_python_runs(name, tmp_path, monkeypatch):
    called = []

    def campaign(*args, **kw):  # it accepts what the real one accepts, and runs nothing
        called.append(inspect.signature(heldfixed_loop.loop.campaign).bind(*args, **kw))
        return {"finished": True, "stopped": "", "final": "000", "test": {"000": {"success": 1}}}

    monkeypatch.setattr(heldfixed_loop, "campaign", campaign)
    monkeypatch.setitem(sys.modules, "my_tasks", SimpleNamespace(USECASE=usecase()))
    here = {"USECASE": usecase(), "edit_with_my_agent": lambda task, harness: "a note"}
    exec(compile(blocks(name, "python"), name, "exec"), here)
    if name == "README.md":
        harness = tmp_path / "harness"
        harness.mkdir()
        code = "import json, sys\nprint(json.dumps({'reply': sys.argv[1][::-1], 'cost_usd': 0.01}))"
        (harness / "agent.py").write_text(code)
        [episode] = here["TARGET"].adapter(harness)(usecase().tasks[1:2], 0)
        assert called and episode.reply == "enots" and episode.error is None
        assert episode.cost_usd == 0.01  # --max-usd needs it
        (harness / "agent.py").write_text("raise SystemExit('no key')")
        [episode] = here["TARGET"].adapter(harness)(usecase().tasks[1:2], 0)
        assert episode.error == "exit code 1: no key\n"
    else:
        (tmp_path / "TASK.md").write_text("Improve this harness")
        assert here["my_improver"](tmp_path).note == "a note"
        (tmp_path / "agent.py").write_text("MODEL = 'provider/model-id'  # stone")
        assert here["validate"](tmp_path) == ["it copies development tasks: stone"]


@pytest.mark.parametrize("name", [*DOCUMENTS, "examples/sql_desk/README.md"])
def test_the_commands_exist(name):
    commands = re.findall(r"^(?:uv run )?heldfixed-loop (.*)", blocks(name, "bash"), flags=re.M)
    assert commands
    for command in commands:
        _parser().parse_args(shlex.split(command, comments=True))


def test_the_improvers_of_the_guide_exist():
    table = re.findall(
        r"^\| `((?:claude_code|openai_agent)\(.*?\))`.*?`(--backend \w+)`",
        (ROOT / "docs/guide.md").read_text("utf-8"),
        flags=re.M,
    )
    assert len(table) == 2
    for call, option in table:
        described = eval(call, {**vars(heldfixed_loop), "model": "one-model"}).describe
        args = _parser().parse_args(["run", "t:T", "out", "--model", "one-model", *option.split()])
        assert _improver(args).describe["kind"] == described["kind"]
