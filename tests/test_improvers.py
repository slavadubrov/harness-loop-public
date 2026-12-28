"""Improvers that are other programs, and what the loop does with their work."""

import json
import shlex
import shutil
import sys
from pathlib import Path

import pytest
from test_loop import ONCE, REVERSE, SEED, target, write

from heldfixed_loop import Proposal, campaign, claude_code, command, read_ledger
from heldfixed_loop.saved import spent

EDIT = f"open('harness/harness.py', 'w').write({REVERSE!r})"


@pytest.fixture
def workspace(tmp_path):
    (tmp_path / "ws" / "harness").mkdir(parents=True)
    (tmp_path / "ws" / "harness" / "harness.py").write_text(SEED)
    return tmp_path / "ws"


@pytest.fixture
def claude(tmp_path, monkeypatch):
    """Puts a program named claude first on the PATH. It edits the harness and prints a reply."""

    def install(reply: dict | list, status: int = 0) -> None:
        program = tmp_path / "bin" / "claude"
        program.parent.mkdir(exist_ok=True)
        lines = (EDIT, "import sys", f"print({json.dumps(reply)!r})", f"sys.exit({status})")
        program.write_text("\n".join((f"#!{sys.executable}", *lines)))
        program.chmod(0o755)
        monkeypatch.setenv("PATH", f"{program.parent}:/usr/bin:/bin")

    return install


# -- Claude Code ------------------------------------------------------------------------------


def test_claude_code_edits_the_workspace_and_reports_its_cost(workspace, claude):
    refused = {"tool_name": "Read", "tool_input": {"file_path": "/etc/hosts"}}
    claude(
        {
            "result": "done",
            "total_cost_usd": 0.12,
            "modelUsage": {"claude-sonnet": {}},
            "permission_denials": [refused],
        }
    )
    p = claude_code()(workspace)
    assert (workspace / "harness" / "harness.py").read_text() == REVERSE
    assert p.error is None and p.cost_usd == 0.12 and p.model == "claude-sonnet"
    assert p.denied == ['Read {"file_path": "<outside the workspace>/etc/hosts"}']


def test_claude_code_at_its_limit_has_failed(workspace, claude):
    claude({"is_error": True, "result": "over the budget", "total_cost_usd": 2.1}, status=1)
    p = claude_code()(workspace)
    assert p.error == "over the budget" and p.cost_usd == 2.1


def test_claude_code_that_stopped_early_has_failed_without_is_error(workspace, claude):
    # The documentation does not promise is_error for these.
    claude({"subtype": "error_max_budget_usd", "errors": ["over $2"], "total_cost_usd": 2.1})
    p = claude_code()(workspace)
    assert p.error == "over $2" and p.cost_usd == 2.1
    claude({"subtype": "error_max_turns"})
    assert "error_max_turns" in claude_code()(workspace).error


def test_claude_code_with_the_verbose_setting_prints_every_message(workspace, claude):
    # Seen with Claude Code 2.1.358 and "verbose": true in the user's settings.
    claude([{"type": "system"}, {"type": "result", "subtype": "success", "total_cost_usd": 0.4}])
    p = claude_code()(workspace)
    assert p.error is None and p.cost_usd == 0.4


def test_a_campaign_continues_with_another_limit_or_version_of_claude(claude):
    claude({})
    assert claude_code(budget_usd=0.5).describe == claude_code(budget_usd=2.0).describe
    assert claude_code("opus").describe != claude_code("sonnet").describe
    assert "version" not in claude_code().describe


def test_a_program_that_is_not_installed_is_named_before_the_campaign(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(FileNotFoundError, match="claude"):
        claude_code()
    with pytest.raises(FileNotFoundError, match="my-agent"):
        command(["my-agent", "--yes"])


# -- any command ------------------------------------------------------------------------------


def test_a_command_can_be_named_from_the_current_folder(workspace, tmp_path, monkeypatch):
    script = tmp_path / "improve.sh"
    script.write_text(f"#!/bin/sh\n{shlex.join([sys.executable, '-c', EDIT])}\n")
    script.chmod(0o755)
    monkeypatch.chdir(tmp_path)
    improver = command(["./improve.sh"])
    assert improver(workspace).error is None
    assert (workspace / "harness" / "harness.py").read_text() == REVERSE
    assert improver.describe["argv"] == ["./improve.sh"]  # the same on another machine


def test_output_that_is_not_utf_8_does_not_spoil_a_proposal(workspace):
    code = f"{EDIT}; import sys; sys.stdout.buffer.write(b'Gr\\xf6\\xdfe'); sys.exit(%s)"
    assert command([sys.executable, "-c", code % 0])(workspace).error is None
    assert "exited with 3" in command([sys.executable, "-c", code % 3])(workspace).error


# -- a proposal that was paid for -------------------------------------------------------------


def deletes_its_harness(ws):
    shutil.rmtree(ws / "harness")


def writes_a_latin_1_note(ws):
    write(REVERSE, "")(ws / "harness")
    (ws / "NOTE.md").write_bytes("Größe geändert".encode("latin-1"))


def writes_latin_1_code(ws):
    (ws / "harness" / "more.py").write_bytes("# Größe\n".encode("latin-1"))


def leaves_a_broken_link(ws):
    write(REVERSE, "")(ws / "harness")
    (ws / "harness" / "link").symlink_to("nowhere")


def reads_code(harness: Path) -> list[str]:
    """A validate() that cannot read every file."""
    return ["it prints"] if "print" in "".join(p.read_text() for p in harness.rglob("*.py")) else []


@pytest.mark.filterwarnings("ignore:harness '001'")  # an empty harness does not load
@pytest.mark.parametrize(
    ("act", "decision", "reason"),
    [
        (deletes_its_harness, "screened", "development success 0.00"),
        (writes_a_latin_1_note, "adopt", "success is higher"),
        (writes_latin_1_code, "invalid", "UnicodeDecodeError"),
        (leaves_a_broken_link, "adopt", "success is higher"),
    ],
)
def test_an_odd_change_is_still_a_candidate(tmp_path, act, decision, reason):
    def improver(ws):
        act(ws)
        return Proposal(cost_usd=1.0)

    t, out = target(tmp_path, validate=reads_code), tmp_path / "run"
    r = campaign(t, improver, out, trials=ONCE, max_candidates=1, test=False)
    row = read_ledger(out)[1]
    assert row["decision"] == decision and reason in row["reasons"][0]
    assert r["finished"] and r["spent"]["improver_usd"] == 1.0


def test_a_change_that_cannot_be_saved_stops_the_campaign_and_keeps_its_cost(tmp_path):
    def improver(ws):
        shutil.rmtree(ws / "harness")
        (ws / "harness").write_text("a file")
        return Proposal(cost_usd=1.0)

    out = tmp_path / "run"
    r = campaign(target(tmp_path), improver, out, trials=ONCE)
    assert not r["finished"] and "FileExistsError" in r["stopped"]
    assert spent(out, read_ledger(out))["improver_usd"] == 1.0


def test_an_improver_may_return_nothing(tmp_path):
    out = tmp_path / "run"
    r = campaign(target(tmp_path), lambda ws: write(REVERSE, "")(ws / "harness") or None, out)
    assert r["final"] == "001" and r["spent"]["improver_unknown"] == 1


def test_an_improver_that_returns_something_else_has_failed(tmp_path):
    r = campaign(target(tmp_path), lambda ws: "a note", tmp_path / "run", trials=ONCE)
    assert not r["finished"] and "an improver returns a Proposal, not 'a note'" in r["stopped"]


def test_a_starting_harness_that_validate_refuses_is_named_before_any_run(tmp_path):
    t, out = target(tmp_path, validate=reads_code), tmp_path / "run"
    (t.seed / "harness.py").write_text(SEED + "print('hello')\n")
    with pytest.raises(ValueError, match=r"validate refuses .* it prints"):
        campaign(t, command(["true"]), out)
    assert not out.exists()
