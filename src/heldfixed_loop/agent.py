"""An improver on the OpenAI Responses API: a small agent with five file tools.

It uses the standard library only. No tool leaves the workspace, and none runs a command.
"""

from __future__ import annotations

import http.client
import inspect
import json
import os
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable
from itertools import count, islice
from pathlib import Path
from typing import Any

from heldfixed_loop.improvers import PROMPT, Described, local
from heldfixed_loop.target import Improver, Proposal
from heldfixed_loop.workspace import scrub

# Dollars per token (2026-11): input, cached input, input written to the cache, output.
PRICES = {
    "gpt-6.2-sol": (2e-6, 1e-7, 2.5e-6, 1e-5),
    "gpt-6.1-terra": (1e-6, 5e-8, 1.25e-6, 5e-6),
}
SYSTEM = """\
You are an automated harness engineering improver working inside a temporary workspace.

Read `TASK.md` in the workspace root first, then inspect `harness/`, `feedback/` (if
present), `history.md`, and `reference/` (if present). Use only the provided file tools.
Make one focused edit strictly inside `harness/` that addresses the failures without
hard-coding or copying development task inputs, write `NOTE.md` in the workspace root
explaining what you changed and why, then stop with a concise plain-text summary."""
HIDDEN = ("__pycache__", ".git", ".pytest_cache", ".ruff_cache", ".DS_Store")
BINARY = (".pyc", ".pyo", ".sqlite", ".db")
BUSY = (429, 500, 502, 503, 504)


def openai_agent(
    model: str = "gpt-6.2-sol",
    *,
    url: str = "https://api.openai.com/v1",
    reasoning_effort: str = "medium",
    budget_usd: float = 1.5,
    max_steps: int = 30,
    timeout: float = 600.0,
) -> Improver:
    """An agent that reads and edits the workspace with file tools. ``budget_usd`` limits one
    proposal when the price of the model is known; see PRICES. An agent that reaches a limit
    before it is done has failed: a score of half an edit would say nothing about the idea."""
    _key()  # a missing key is an error before the campaign pays for its first runs

    def propose(workspace: Path) -> Proposal:
        root, end = workspace.resolve(), time.monotonic() + timeout
        proposal = Proposal(model=model, cost_usd=0.0)
        items: list[dict[str, Any]] = [{"role": "user", "content": PROMPT}]
        body = {
            "model": model,
            "instructions": SYSTEM,
            "tools": [declare(tool) for tool in TOOLS.values()],
            "max_output_tokens": 16384,
            "store": False,
            "include": ["reasoning.encrypted_content"],
            "reasoning": {"effort": reasoning_effort},
        }
        try:
            for step in count():
                left, cost = end - time.monotonic(), proposal.cost_usd
                if step == max_steps or left <= 0 or (cost or 0.0) >= budget_usd:
                    raise RuntimeError(
                        f"not done after {step} steps and"
                        f" {'an unknown cost' if cost is None else f'${cost:.2f}'}; its limits are"
                        f" {max_steps} steps, ${budget_usd:g} and {timeout:g} s"
                    )
                reply = _ask(url, body | {"input": items}, left)
                proposal.cost_usd = _add(proposal.cost_usd, _price(model, reply.get("usage")))
                output = reply.get("output") or []
                calls = [item for item in output if item.get("type") == "function_call"]
                if not calls:
                    cut = reply.get("error") or reply.get("incomplete_details")
                    if cut or not output:
                        found = f"cut: {json.dumps(cut)}" if cut else "empty"
                        raise RuntimeError(f"the reply of the API is {found}")
                    break
                items += output
                items += [
                    {
                        "type": "function_call_output",
                        "call_id": call["call_id"],
                        "output": use(call["name"], call["arguments"], root, proposal.denied),
                    }
                    for call in calls
                ]
        except Exception as exc:  # here, and not in the campaign, the cost is known
            text = str(exc) if isinstance(exc, RuntimeError) else repr(exc)
            proposal.error = scrub(text)[-500:]
        return proposal

    return Described(
        propose,
        {
            "kind": "openai-agent",
            "model": model,
            "url": url,
            "reasoning_effort": reasoning_effort,
            "tools": list(TOOLS),
        },
    )


# -- the tools -------------------------------------------------------------------------------


class _Outside(Exception):
    """A tool call named a path outside the workspace."""


def _inside(root: Path, path: str) -> Path:
    found = (root / path).resolve()  # an absolute path replaces the root
    if not found.is_relative_to(root):
        raise _Outside
    return found


def _text_files(root: Path, paths: Iterable[Path]) -> list[Path]:
    """The files among ``paths`` that a tool may show."""
    return [
        p
        for p in sorted(paths)
        if p.is_file()
        and p.resolve().is_relative_to(root)
        and p.suffix not in BINARY
        and not set(p.relative_to(root).parts) & set(HIDDEN)
    ]


def _first(lines: Iterable[str], most: int) -> str:
    shown = list(islice(lines, most + 1))
    more = [f"... [the first {most}]"] if len(shown) > most else []
    return "\n".join(shown[:most] + more) or "(nothing found)"


def read_file(root: Path, path: str, start_line: int = 1, end_line: int = 400) -> str:
    """Read a text file inside the workspace. Every line starts with its number, from 1."""
    lines = _inside(root, path).read_text(encoding="utf-8", errors="replace").splitlines()
    if not 1 <= start_line <= end_line:
        raise ValueError("start_line must be at least 1 and at most end_line")
    text = "\n".join(
        f"{n}: {line}" for n, line in enumerate(lines[start_line - 1 : end_line], start_line)
    )
    if len(text) > 30_000:
        text = text[:30_000] + "\n... [the first 30,000 characters]"
    if end_line < len(lines):
        text += f"\n... [lines {start_line} to {end_line} of {len(lines)}]"
    return text or "(no lines)"


def edit_file(root: Path, path: str, old_text: str, new_text: str) -> str:
    """Replace a text that occurs exactly once in a file inside the workspace."""
    file = _inside(root, path)
    saved = file.read_bytes().decode("utf-8")
    text = saved.replace("\r\n", "\n")  # as read_file shows it
    if not old_text or (found := text.count(old_text)) != 1:
        raise ValueError(f"old_text occurs {found if old_text else 0} times; it must occur once")
    text = text.replace(old_text, new_text)
    file.write_bytes((text.replace("\n", "\r\n") if "\r\n" in saved else text).encode("utf-8"))
    return f"Edited {path}."


def write_file(root: Path, path: str, content: str) -> str:
    """Write a whole file inside the workspace. Missing folders are created."""
    file, data = _inside(root, path), content.encode("utf-8")
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(data)
    return f"Wrote {path}."


def glob_files(root: Path, pattern: str) -> str:
    """List the files inside the workspace that match a pattern: '**/*' or 'harness/*.py'."""
    if Path(pattern).is_absolute() or ".." in Path(pattern).parts:
        raise _Outside
    found = _text_files(root, root.glob(pattern))
    return _first((p.relative_to(root).as_posix() for p in found), 200)


def grep_files(root: Path, pattern: str, path: str = ".") -> str:
    """Search the text files inside the workspace with a Python regular expression."""
    start, expression = _inside(root, path), re.compile(pattern)
    files = _text_files(root, [start] if start.is_file() else start.rglob("*"))
    found = (
        f"{file.relative_to(root).as_posix()}:{n}:{line[:240]}"
        for file in files
        for n, line in enumerate(file.read_text("utf-8", errors="replace").splitlines(), 1)
        if expression.search(line)
    )
    return _first(found, 100)


TOOLS: dict[str, Callable[..., str]] = {
    tool.__name__: tool for tool in (read_file, edit_file, write_file, glob_files, grep_files)
}


def declare(tool: Callable[..., str]) -> dict[str, Any]:
    """A tool as the API wants it, from its signature and its docstring."""
    parameters = list(inspect.signature(tool).parameters.values())[1:]  # without the root
    kinds = {"str": "string", "int": "integer"}
    return {
        "type": "function",
        "name": tool.__name__,
        "description": tool.__doc__,
        "parameters": {
            "type": "object",
            "properties": {p.name: {"type": kinds[p.annotation]} for p in parameters},
            "required": [p.name for p in parameters if p.default is p.empty],
            "additionalProperties": False,
        },
    }


def use(name: str, arguments: str, root: Path, denied: list[str]) -> str:
    """The answer to one tool call. A call that cannot work gets an answer too: the model can
    correct it, and an exception would stop the campaign."""
    values: Any = {}
    try:
        values = json.loads(arguments or "{}")
        if name not in TOOLS:
            raise _Outside
        return TOOLS[name](root, **values)
    except _Outside:
        denied.append(f"{name} {json.dumps(local(values, root))}")
        return f"Refused: {name} may not do that. Use the tools you have, inside the workspace."
    except Exception as exc:
        return f"Error: {exc}".replace(f"{root}/", "").replace(str(root), ".")


# -- the API ---------------------------------------------------------------------------------


def _key() -> str:
    """The API key from the environment, or from .env.local or .env in the current folder."""
    texts = [f"OPENAI_API_KEY={os.environ.get('OPENAI_API_KEY', '')}"]
    texts += [p.read_text("utf-8") for p in (Path(".env.local"), Path(".env")) if p.is_file()]
    for text in texts:
        # No \s before the key: it also matches the end of the line, and the next line may be
        # another secret.
        line = r"^[ \t]*(?:export[ \t]+)?OPENAI_API_KEY[ \t]*=[ \t]*['\"]?([^\s'\"#][^\s'\"]*)"
        if found := re.search(line, text, re.MULTILINE):
            return found[1]
    raise ValueError("set OPENAI_API_KEY in the environment, in .env.local or in .env")


def _ask(url: str, body: dict[str, Any], seconds: float) -> dict[str, Any]:
    """One request. A provider that is busy is asked again."""
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {_key()}"}
    request = urllib.request.Request(
        url.rstrip("/") + "/responses", json.dumps(body).encode(), headers
    )
    for wait in (1, 2, 4, 0):  # no wait after the last attempt
        try:
            with urllib.request.urlopen(request, timeout=max(1.0, seconds)) as reply:
                return json.load(reply)
        except urllib.error.HTTPError as exc:
            with exc:
                reason = f"HTTP {exc.code} from the API: {_message(exc)}"
            if not wait or exc.code not in BUSY:
                raise RuntimeError(reason) from None
        except TimeoutError:
            raise RuntimeError(f"the API did not answer in {seconds:.0f} seconds") from None
        except (OSError, http.client.HTTPException) as exc:  # no connection, or a lost one
            if not wait:
                reason = getattr(exc, "reason", exc)
                raise RuntimeError(f"no connection to the API: {reason}") from None
        time.sleep(wait)
    raise AssertionError("the last attempt returns or raises")


def _message(exc: urllib.error.HTTPError) -> str:
    text = exc.read().decode("utf-8", errors="replace")
    try:
        return json.loads(text)["error"]["message"][:200]
    except (ValueError, KeyError, TypeError):
        return text[:200]


def _price(model: str, usage: dict[str, Any] | None) -> float | None:
    """The cost of one reply; None when the price or the usage is unknown."""
    if model not in PRICES or not usage:
        return None
    details = usage.get("input_tokens_details") or {}
    cached = details.get("cached_tokens") or 0
    written = details.get("cache_write_tokens") or 0
    counts = (usage["input_tokens"] - cached - written, cached, written, usage["output_tokens"])
    return sum(n * price for n, price in zip(counts, PRICES[model], strict=True))


def _add(total: float | None, step: float | None) -> float | None:
    return None if total is None or step is None else total + step
