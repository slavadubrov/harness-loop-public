"""Improve an agent harness in a closed loop with the model held fixed."""

from importlib.metadata import version

from heldfixed_loop.agent import openai_agent
from heldfixed_loop.improvers import claude_code, command, scripted
from heldfixed_loop.loop import campaign, non_dominated
from heldfixed_loop.report import regrade, report, trajectory_svg
from heldfixed_loop.saved import read_ledger
from heldfixed_loop.target import Finished, Proposal, Target
from heldfixed_loop.workspace import files, patch, scrub

__version__ = version("heldfixed-loop")

__all__ = [
    "Finished",
    "Proposal",
    "Target",
    "campaign",
    "claude_code",
    "command",
    "files",
    "non_dominated",
    "openai_agent",
    "patch",
    "read_ledger",
    "regrade",
    "report",
    "scripted",
    "scrub",
    "trajectory_svg",
]
