"""The agent on the OpenAI API: its tools, its costs and its errors. Nothing calls the API."""

import http.client
import io
import json
import urllib.error
import urllib.request

import pytest

from heldfixed_loop import openai_agent
from heldfixed_loop.agent import TOOLS, declare, use

SEED = "def reply(word):\n    return word\n"
REVERSE = "def reply(word):\n    return word[::-1]\n"


@pytest.fixture
def workspace(tmp_path):
    ws = tmp_path / "ws"
    (ws / "harness").mkdir(parents=True)
    (ws / "TASK.md").write_text("# Task\nReverse the word.\n")
    (ws / "harness" / "harness.py").write_text(SEED)
    (tmp_path / "secret.txt").write_text("do-not-read")
    return ws


def call(name, **arguments):
    return {
        "type": "function_call",
        "call_id": f"{name}-1",
        "name": name,
        "arguments": json.dumps(arguments),
    }


def says(text="Done."):
    return {"type": "message", "content": [{"type": "output_text", "text": text}]}


def reply(*output, tokens=(100, 10), cached=0):
    usage = {"input_tokens": tokens[0], "output_tokens": tokens[1]}
    return {"output": output, "usage": usage | {"input_tokens_details": {"cached_tokens": cached}}}


@pytest.fixture
def api(monkeypatch):
    """The replies that the API gives, in order, and the requests it got."""
    replies, requests = [], []

    def urlopen(request, timeout=0):
        requests.append(json.loads(request.data) | {"timeout": timeout})
        answer = replies.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return io.BytesIO(json.dumps(answer).encode())

    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-used")
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    monkeypatch.setattr("time.sleep", lambda seconds: requests.append(f"slept {seconds}"))
    return replies, requests


def busy(code=429, message="slow down"):
    body = io.BytesIO(json.dumps({"error": {"message": message}}).encode())
    return urllib.error.HTTPError("https://api", code, "busy", {}, body)


def test_the_agent_edits_the_workspace_and_knows_its_cost(workspace, api):
    replies, requests = api
    replies += [
        reply(
            call("read_file", path="TASK.md"),
            call("read_file", path="../secret.txt"),
            call("read_file", path="/etc/hosts"),
            tokens=(1000, 100),
            cached=400,
        ),
        reply(
            call(
                "edit_file",
                path="harness/harness.py",
                old_text="    return word",
                new_text="    return word[::-1]",
            ),
            call("write_file", path="NOTE.md", content="Reversed the string."),
            tokens=(2000, 200),
            cached=1000,
        ),
        reply(says(), tokens=(500, 20)),
    ]
    p = openai_agent("gpt-6.2-sol")(workspace)
    assert p.error is None and p.model == "gpt-6.2-sol"
    assert (workspace / "harness" / "harness.py").read_text() == REVERSE
    assert (workspace / "NOTE.md").read_text() == "Reversed the string."
    # 600 new, 400 cached and 100 output tokens, then 1000, 1000 and 200, then 500, 0 and 20.
    assert p.cost_usd == pytest.approx(0.00224 + 0.00410 + 0.00120)
    assert len(p.denied) == 2 and "../secret.txt" in p.denied[0]
    assert "<outside the workspace>/etc/hosts" in p.denied[1]
    sent = json.dumps(requests)
    assert "Reverse the word." in sent and "do-not-read" not in sent


def test_an_unknown_price_is_unknown_not_zero(workspace, api):
    replies, _ = api
    replies += [reply(says())]
    assert openai_agent("another-model")(workspace).cost_usd is None
    replies += [{"output": [says()]}]  # no usage in the reply
    assert openai_agent("gpt-6.2-sol")(workspace).cost_usd is None


def test_an_agent_that_reaches_a_limit_has_failed(workspace, api):
    # Its edit is half done, and a score of it says nothing about the idea.
    replies, requests = api
    replies += [reply(call("read_file", path="TASK.md"), tokens=(100_000, 0))] * 9
    p = openai_agent("gpt-6.2-sol", budget_usd=0.5)(workspace)
    assert p.error == "not done after 3 steps and $0.60; its limits are 30 steps, $0.5 and 600 s"
    assert p.cost_usd == pytest.approx(0.6) and len(requests) == 3
    assert "not done after 2 steps" in openai_agent(max_steps=2)(workspace).error
    assert "not done after 0 steps" in openai_agent(timeout=0)(workspace).error


def test_a_lost_connection_is_tried_again(workspace, api):
    replies, _ = api
    replies += [http.client.RemoteDisconnected("closed"), http.client.IncompleteRead(b"{")]
    replies += [ConnectionResetError(), reply(says())]
    assert openai_agent()(workspace).error is None
    replies += [http.client.RemoteDisconnected("closed without a reply")] * 4
    assert "closed without a reply" in openai_agent()(workspace).error


def test_a_reply_that_the_api_cut_is_an_error(workspace, api):
    # Without a tool call it looks like the end of the work.
    replies, _ = api
    cut = {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}}
    replies += [cut | {"output": [{"type": "reasoning", "summary": []}]}]
    assert "max_output_tokens" in openai_agent()(workspace).error


def test_a_text_that_cannot_be_written_leaves_the_file_alone(workspace):
    content = json.dumps({"path": "harness/harness.py", "content": "half \ud83d of an emoji"})
    assert use("write_file", content, workspace, []).startswith("Error: ")
    assert (workspace / "harness" / "harness.py").read_text() == SEED


def test_an_edit_keeps_the_line_ends_of_a_file(workspace):
    file = workspace / "harness" / "dos.py"
    file.write_bytes(b"one\r\ntwo\r\nthree\r\n")
    edit = {"path": "harness/dos.py", "old_text": "one\ntwo", "new_text": "1\n2"}
    assert use("edit_file", json.dumps(edit), workspace, []).startswith("Edited")
    assert file.read_bytes() == b"1\r\n2\r\nthree\r\n"


def test_a_busy_provider_is_asked_again_and_an_error_is_reported(workspace, api, monkeypatch):
    replies, requests = api
    replies += [busy(), busy(503), reply(says())]
    assert openai_agent()(workspace).error is None
    assert [r for r in requests if isinstance(r, str)] == ["slept 1", "slept 2"]
    replies += [busy(400, "no such model")]
    assert openai_agent()(workspace).error == "HTTP 400 from the API: no such model"
    replies += [urllib.error.URLError("no route")] * 4
    assert "no route" in openai_agent()(workspace).error and not replies
    replies += [TimeoutError()]
    assert "did not answer" in openai_agent(timeout=60)(workspace).error
    assert 1 <= requests[-1]["timeout"] <= 60
    replies += [{"output": []}]
    assert "empty" in openai_agent()(workspace).error


def test_the_key_can_be_in_a_file(workspace, api, monkeypatch, tmp_path):
    replies, _ = api
    monkeypatch.delenv("OPENAI_API_KEY")
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValueError, match="set OPENAI_API_KEY"):  # before a campaign starts
        openai_agent()
    (tmp_path / ".env").write_text("# keys\nOTHER=1\nexport OPENAI_API_KEY='from-a-file'\n")
    replies += [reply(says())]
    assert openai_agent()(workspace).error is None


@pytest.mark.parametrize("line", ["OPENAI_API_KEY=", 'OPENAI_API_KEY=""', "OPENAI_API_KEY= # none"])
def test_an_empty_key_does_not_take_the_next_line(monkeypatch, tmp_path, line):
    # That line is another secret, and it would go to the API.
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env.local").write_text(f"{line}\nDATABASE_PASSWORD=do-not-send\n")
    with pytest.raises(ValueError, match="set OPENAI_API_KEY"):
        openai_agent()
    (tmp_path / ".env").write_text("OPENAI_API_KEY = from-the-other-file\n")
    openai_agent()


def test_a_reply_that_makes_no_sense_is_an_error_that_keeps_the_cost(workspace, api):
    replies, _ = api
    replies += [reply(call("read_file", path="TASK.md"), tokens=(1000, 0))]
    replies += [reply({"type": "function_call", "name": "read_file"})]
    p = openai_agent("gpt-6.2-sol")(workspace)
    assert "KeyError('call_id')" in p.error and p.cost_usd == pytest.approx(0.002 + 0.0003)


def test_the_tools_read_search_and_list(workspace):
    denied = []

    def answer(name, **arguments):
        return use(name, json.dumps(arguments), workspace, denied)

    assert answer("read_file", path="harness/harness.py", start_line=2) == "2:     return word"
    assert "[lines 1 to 1 of 2]" in answer("read_file", path="harness/harness.py", end_line=1)
    (workspace / "harness" / "__pycache__").mkdir()
    (workspace / "harness" / "__pycache__" / "harness.pyc").write_bytes(b"return")
    assert answer("glob_files", pattern="**/*").splitlines() == ["TASK.md", "harness/harness.py"]
    assert answer("glob_files", pattern="*.txt") == "(nothing found)"
    assert answer("grep_files", pattern="ret.rn") == "harness/harness.py:2:    return word"
    assert answer("grep_files", pattern="word", path="TASK.md") == "TASK.md:2:Reverse the word."
    (workspace / "many.txt").write_text("x\n" * 500)
    assert "[the first 100]" in answer("grep_files", pattern="x", path="many.txt")
    assert denied == []


def test_no_tool_leaves_the_workspace(workspace):
    (workspace / "link").symlink_to(workspace.parent / "secret.txt")
    denied = []
    for name, arguments in (
        ("read_file", {"path": "link"}),
        ("write_file", {"path": "../new.txt", "content": "x"}),
        ("edit_file", {"path": "link", "old_text": "do", "new_text": "x"}),
        ("glob_files", {"pattern": "../*"}),
        ("glob_files", {"pattern": "/etc/*"}),
        ("grep_files", {"pattern": "do", "path": ".."}),
        ("run_command", {"command": "ls"}),
    ):
        assert use(name, json.dumps(arguments), workspace, denied).startswith("Refused")
    assert len(denied) == 7
    assert "link" not in use("glob_files", '{"pattern": "*"}', workspace, denied)
    assert "do-not" not in use("grep_files", '{"pattern": "do-not"}', workspace, denied)
    assert (workspace.parent / "secret.txt").read_text() == "do-not-read" and len(denied) == 7


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("write_file", '{"path": "harness", "content": "a folder"}'),
        ("write_file", '{"path": "harness/harness.py/new.py", "content": "below a file"}'),
        ("read_file", '{"path": "harness/missing.py"}'),
        ("read_file", '{"path": "harness/harness.py", "start_line": "first"}'),
        ("read_file", '{"path": "harness/harness.py", "start_line": 0}'),
        ("read_file", '{"path": "bad\\u0000name"}'),
        ("read_file", '{"file": "harness/harness.py"}'),
        ("read_file", "[1]"),
        ("read_file", "not JSON"),
        ("edit_file", '{"path": "harness/harness.py", "old_text": "word", "new_text": "x"}'),
        ("edit_file", '{"path": "harness/harness.py", "old_text": "", "new_text": "x"}'),
        ("grep_files", '{"pattern": "("}'),
        ("grep_files", '{"pattern": 7}'),
        ("grep_files", '{"pattern": "a{99999999999}"}'),  # an OverflowError
        ("read_file", "[" * 100_000),  # a RecursionError
    ],
)
def test_a_call_that_cannot_work_is_answered(workspace, name, arguments):
    denied = []
    answer = use(name, arguments, workspace, denied)
    assert answer.startswith("Error: ") and str(workspace) not in answer and not denied
    assert (workspace / "harness" / "harness.py").read_text() == SEED


def test_a_tool_is_declared_by_its_signature():
    assert declare(TOOLS["grep_files"]) == {
        "type": "function",
        "name": "grep_files",
        "description": TOOLS["grep_files"].__doc__,
        "parameters": {
            "type": "object",
            "properties": {"pattern": {"type": "string"}, "path": {"type": "string"}},
            "required": ["pattern"],
            "additionalProperties": False,
        },
    }
    lines = declare(TOOLS["read_file"])["parameters"]["properties"]["start_line"]
    assert lines == {"type": "integer"}
