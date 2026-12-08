"""The WAA agent's own tools, beside agent-core's cua tools (which act through WindowsBackend).

- powershell: the Windows counterpart of the OSWorld agent's bash. It runs hidden
  (not typed into a visible terminal as bash is on OSWorld), with a 100 s cap: WAA's
  guest server kills any command at 120 s.
- close_window: WM_CLOSE to the windows whose title (or program) matches, then a check.

The powershell tool carries the benchmark-integrity check itself: the OSWorld
rail (jiuwen/rails/benchmark_integrity_rail.py) matches only OSWorld's sources
and only tools named bash/code/..., so on WAA it would block nothing.
The logic is in plain functions (run_powershell, close_windows) so it is
testable without agent-core's tool wrapper.
"""
from __future__ import annotations

import re
import time
from typing import Any, List, Set

from jiuwen.waa.backend import WindowsBackend

_MAX_OUTPUT_CHARS = 20000

# WAA's task files and graders are public: microsoft/WindowsAgentArena (and forks),
# its project site, and the task folder's name. Matched anywhere in a command.
_WAA_SOURCES = re.compile(
    r"windows-?agent-?arena|evaluation_examples_windows",
    re.IGNORECASE)
INTEGRITY_REFUSAL = ("Refused: this command reaches the Windows Agent Arena benchmark's own sources (its task "
                     "files and graders). Do the task on this computer instead.")


def _clip(text: str) -> str:
    if len(text) <= _MAX_OUTPUT_CHARS:
        return text
    half = _MAX_OUTPUT_CHARS // 2
    return f"{text[:half]}\n... [{len(text) - _MAX_OUTPUT_CHARS} characters cut] ...\n{text[-half:]}"


def source_hits(text: str) -> Set[str]:
    return {m.group(0).lower() for m in _WAA_SOURCES.finditer(text)}


def run_powershell(backend: WindowsBackend, script: str, timeout_s: int, allowed: Set[str] = frozenset()) -> str:
    """allowed: sources the task's own instruction names -- the task's business, not a leak."""
    if source_hits(script) - set(allowed):
        return INTEGRITY_REFUSAL
    try:
        r = backend.guest.powershell(script, timeout_s)
    except Exception as exc:  # noqa: BLE001 - transport failures are the model's to see, not a crash
        return f"powershell failed to run: {exc}"
    parts = [f"exit code: {r['returncode']}"]
    if r["stdout"]:
        parts.append("stdout:\n" + _clip(r["stdout"]))
    if r["stderr"]:
        parts.append("stderr:\n" + _clip(r["stderr"]))
    return "\n".join(parts)


def close_windows(backend: WindowsBackend, window_name: str, by_program: bool = False, settle_s: float = 1.0) -> str:
    try:
        pattern = re.compile(window_name, re.IGNORECASE)
    except re.error as exc:
        return f"close_window: {window_name!r} is not a valid regex ({exc})."

    def matching():
        return [w for w in backend.list_windows() if pattern.search(w.app_name if by_program else w.title)]

    targets = matching()
    if not targets:
        titles = ", ".join(w.title for w in backend.list_windows()) or "(none)"
        return f"close_window: no window matches /{window_name}/, so nothing was closed. Open windows: {titles}."
    for w in targets:
        backend.close(w.window_id)
    time.sleep(settle_s)
    still = [w.title for w in matching()]
    if still:
        return (f"close_window asked {len(targets)} window(s) to close, but {', '.join(still)} is still open -- "
                "it may be showing a save or confirmation dialog. Take a screenshot.")
    return f"Closed: {', '.join(w.title for w in targets)}."


def make_waa_tools(backend: WindowsBackend, instruction: str, settle_s: float = 1.0) -> List[Any]:
    from openjiuwen.core.foundation.tool.tool import tool

    allowed = source_hits(instruction)

    @tool(
        name="powershell",
        description="Run a Windows PowerShell script on this computer (the Windows 11 VM) and return its exit code, "
                    "stdout and stderr. It runs hidden, starting in the user's home folder, as the logged-in user; "
                    "each call is a fresh PowerShell, so variables and the current folder do not carry over. "
                    "Use it for files on disk, searches, registry and settings reads, and checks; anything that "
                    "must happen inside an open application window goes through the GUI tools. A call is "
                    "stopped after timeout_s seconds (at most 100); do not start long-running or interactive "
                    "commands.",
    )
    async def powershell(script: str, timeout_s: int = 60) -> str:
        return run_powershell(backend, script, timeout_s, allowed)

    @tool(
        name="close_window",
        description="Close application windows by a regex over their title (or over the program name, e.g. "
                    "'soffice' or 'Code', with by_program=true), as their X button would. Use it to clear a "
                    "dialog or finished document out of the way, and prefer it over killing the process, which "
                    "loses unsaved work without warning. Save first if the window holds edits: the app may show "
                    "a save dialog instead of closing.",
    )
    async def close_window(window_name: str, by_program: bool = False) -> str:
        return close_windows(backend, window_name, by_program, settle_s)

    return [powershell, close_window]


__all__ = ["INTEGRITY_REFUSAL", "close_windows", "make_waa_tools", "run_powershell", "source_hits"]
