"""Read-only pre-task gate for WAA (``--gate`` / ``--gate-binding``): jiuwen/gate.py's OSWorld gate on Windows.

One look-only pass before the cua agent: it checks the resources the task names and decides
feasibility, then writes two-section notes (Probe evidence, Feasibility) that the cua agent gets
in its query and, with --gate-notes, before every model call (GateNotesRail).

What differs from OSWorld's gate:
  * no skills: WAA has none, so there is no select_skills and no Skill basis section;
  * its file tools are ours: Windows has no sysop read_file/glob/grep here, so list_files,
    read_file and file_type run fixed read-only PowerShell on the guest;
  * probe_bash is probe_powershell (binding mode only, as on OSWorld), behind the same
    benchmark-integrity check as the agent's powershell tool.

A verdict of INFEASIBLE is advice in --gate mode: the cua agent, which can try the application,
makes the call with declare_infeasible. With --gate-binding an INFEASIBLE verdict that carries probe
evidence and a reason ends the task: the infeasible marker is written and the cua agent does not run.
No verdict means FEASIBLE.
"""
from __future__ import annotations

import base64
import json
import os
import re
from dataclasses import dataclass
from typing import Callable, Optional, Set

from openjiuwen.core.foundation.tool.tool import tool
from openjiuwen.core.runner.runner import Runner
from openjiuwen.harness.subagents.cua_agent import create_cua_agent

from jiuwen.rails import dump_trajectory
from jiuwen.waa.backend import WindowsBackend
from jiuwen.waa.tools import run_powershell

# OSWorld's numbers (Intelligence-Indeed's gate_max_steps for binding; 40 after 25 ran out).
BINDING_GATE_MAX_ITERATIONS = 20
GATE_MAX_ITERATIONS = 40
GATE_FINAL_ASK = ("Stop checking: do not call any more tools. Write your answer now, in exactly the format "
                  "above, from what you have found. If the blocker is not confirmed, answer FEASIBLE.")

BINDING_NOTE = """
## Your verdict is final
INFEASIBLE ends the task: nobody tries it after you, and on a task that can be done it scores 0. Answer
INFEASIBLE only when you confirmed the blocker -- the version's menus, settings, `--help` or file formats lack
the feature; the file, device or account does not exist -- and say how under Probe evidence. probe_powershell
runs a PowerShell command out of sight, for looking only: versions, Get-ChildItem, Get-Content, Select-String,
Get-ItemProperty on the registry, Get-Command, `--help`. Never change, create, install, start or stop anything
with it.
"""

GATE_PROMPT = """\
You are the pre-task check for a desktop task on a Windows 11 virtual machine. You do NOT do the task and you
must not change anything: you only look. Another agent does the task after you, guided by your notes, so what
you find decides how it works.

Your tools only look: list_windows, get_window_state, zoom, list_apps (the screen); list_files and read_file
(files on disk); file_type (what a file really is, from its bytes).

Work in this order:
1. Read the request the way the person who wrote it most plausibly meant it, in everyday terms. If it can be
   read more than one way, write the readings down and judge the most ordinary one. Problems in the task's
   own inputs -- a bug in a file, an odd format, a misleading file name -- are usually part of the job.
2. Check the resources: every file, folder, window, page, account or setting the task names exists where it
   says. Look at the open windows and on disk; note exact paths and window titles. Use file_type on any
   input file: trust what its bytes say over its name and over an application's error message. A reference
   that resolves to nothing makes the task infeasible; do not guess which similar thing was meant.
3. Read the task's constraints ("only", "without", "using X", "in <app>", "do not ...") and decide
   feasibility by the rules below.
4. You have at most {budget} tool calls in all; checking is for the verdict, not for doing the task's research.
   Answer in exactly this format, then stop:

VERDICT: FEASIBLE or INFEASIBLE
### Probe evidence
- what you checked and what you saw (paths, window titles, file types, values, versions); what you could
  not confirm
### Feasibility
<one or two sentences: the verdict and why. For INFEASIBLE: the missing feature, file, hardware or account,
and the evidence for it. State facts and the verdict; do not prescribe click sequences.>

INFEASIBLE needs positive evidence; if you could not confirm the blocker by looking, answer FEASIBLE and say
under Probe evidence what is uncertain. A string you cannot find by searching a program binary or a packed
resource file is not evidence either way: judge from what the user would see (menus, settings pages, the
version).

## How a task is judged here

1. The result is read from the computer's state after the agent stops: the files on disk and the open
   application's own state and settings. Every task ends one of two ways: its end state reached and saved, or
   declare_infeasible.

2. An end state, or a capability. Some tasks ask for an end state ("change this value", "put these items in
   order"): reachable in any reliable way within the named application. Others ask the named application for a
   particular capability -- a mode, a command, a format, a way of working. Then that capability is itself what
   is asked. Check whether the application offers it to its users: its menus, dialogs, settings and file
   formats, or an extension from its own extension manager (unless the task rules extensions out). Hard to find
   is not missing. If the capability would have to be built -- a script or macro that imitates it, hand-edited
   files adding what its settings do not offer, or another program doing what the task asks that one
   application to do -- the application does not have it, and the task is infeasible. A task that names several
   applications and is judged by its result file is not such a request.

3. A task is also infeasible when a file, device or account it needs does not exist and cannot be obtained, or
   when its own constraints rule out every way. A reference that resolves to nothing, or to something the task
   never named, makes it infeasible. A device counts as missing only when the thing the setting acts on does
   not exist; a task whose requested state already holds is feasible. A task whose requirements cannot both
   hold is infeasible.
"""

# Fixed read-only scripts: the model fills in a path, never a command. Paths go in base64 so quoting
# cannot turn one into code.
_PATH = "$p = [Environment]::ExpandEnvironmentVariables([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{b64}')))\n"
_LIST = _PATH + ("Get-ChildItem -LiteralPath $p -Force | Select-Object -First 200 | ForEach-Object {{ "
                 "'{{0}}  {{1,12}}  {{2}}' -f $_.Mode, $(if ($_.PSIsContainer) {{ '' }} else {{ $_.Length }}), $_.Name }}")
_READ = _PATH + "Get-Content -LiteralPath $p -TotalCount 300 -Encoding UTF8"
_TYPE = _PATH + ("$i = Get-Item -LiteralPath $p; $b = [IO.File]::ReadAllBytes($p) | Select-Object -First 16; "
                 "'{{0}} bytes, extension {{1}}; first bytes: {{2}}' -f $i.Length, $i.Extension, "
                 "(($b | ForEach-Object {{ $_.ToString('x2') }}) -join ' ')")


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def make_gate_tools(backend: WindowsBackend, allowed: Set[str], binding: bool) -> list:
    def look(template: str, path: str) -> str:
        return run_powershell(backend, template.format(b64=_b64(path)), 30, allowed)

    @tool(name="list_files", description="List a folder on the VM (name, size, mode); %USERPROFILE% etc. expand.")
    async def list_files(path: str) -> str:
        return look(_LIST, path)

    @tool(name="read_file", description="Read the first 300 lines of a text file on the VM.")
    async def read_file(path: str) -> str:
        return look(_READ, path)

    @tool(name="file_type", description="What a file on the VM really is: its size, extension and first 16 bytes "
                                        "in hex (the magic number), whatever its name says.")
    async def file_type(path: str) -> str:
        return look(_TYPE, path)

    tools = [list_files, read_file, file_type]
    if binding:
        @tool(name="probe_powershell",
              description="Run a PowerShell command on the VM out of sight and return its output, for looking "
                          "only (versions, Get-ChildItem, Get-Content, registry reads, --help). It must not "
                          "change anything.")
        async def probe_powershell(script: str) -> str:
            return run_powershell(backend, script, 30, allowed)[:4000]

        tools.append(probe_powershell)
    return tools


@dataclass
class GateResult:
    verdict: Optional[str]  # "FEASIBLE", "INFEASIBLE", or None when no verdict line was found
    notes: str = ""
    raw: str = ""

    @property
    def infeasible(self) -> bool:
        return self.verdict == "INFEASIBLE"

    @property
    def infeasible_reason(self) -> str:
        match = re.search(r"### Feasibility\s*\n(.+?)(?=\n### |\Z)", self.raw, re.S)
        return match.group(1).strip() if match else ""

    @property
    def binding_infeasible(self) -> bool:
        """INFEASIBLE with probe evidence and a stated reason: what --gate-binding stops on."""
        return self.infeasible and "### Probe evidence" in self.raw and bool(self.infeasible_reason)

    def handoff(self, instruction: str) -> str:
        """The cua agent's query: the task, then the gate's notes."""
        if not self.notes:
            return instruction
        if self.infeasible:
            lead = ("A read-only pre-task check judged this task INFEASIBLE (reason at the end of its notes). It "
                    "could only look, not try, so verify it: try the named application's own way once (open the "
                    "file, look in its menus and dialogs). If the blocker holds, call declare_infeasible; if the "
                    "application can do it after all, do the task, following the notes.")
        else:
            lead = "Probe evidence is what the check saw before you started; Feasibility is its verdict."
        return f"{instruction}\n\n## Notes from a read-only pre-task check\n{lead}\n\n{self.notes}"


def parse_gate_output(text: str) -> GateResult:
    verdict = re.search(r"VERDICT:\s*\**\s*(FEASIBLE|INFEASIBLE)", text, re.I)
    first_section = text.find("### ")
    return GateResult(verdict=verdict.group(1).upper() if verdict else None,
                      notes=text[first_section:].strip() if first_section != -1 else "", raw=text)


def _parse_result(result) -> GateResult:
    text = result.get("output", "") if isinstance(result, dict) else str(result)
    return parse_gate_output(text if isinstance(text, str) else str(text))


async def run_gate(model, instruction: str, *, tools: list, rails: list, workspace: str, results_dir: str,
                   session_prefix: str, log: Callable[[str], None], binding: bool = False) -> GateResult:
    """Run the gate once (Runner must already be started) and record its output under results_dir."""
    log(f"Gate tools: {sorted(t.card.name for t in tools)}")
    budget = BINDING_GATE_MAX_ITERATIONS if binding else GATE_MAX_ITERATIONS
    agent = create_cua_agent(
        model,
        system_prompt=GATE_PROMPT.format(budget=budget - 5) + (BINDING_NOTE if binding else ""),
        tools=tools,
        rails=rails,
        language="en",
        max_iterations=budget,
        workspace=workspace,
        cua_capabilities=["core"],  # perception only: no input, no app launch
        parallel_tool_calls=False,
    )
    session_id = f"{session_prefix}-gate"
    try:
        await agent.ensure_initialized()
        gate = _parse_result(await Runner.run_agent(agent, {"query": f"TASK: {instruction}"}, session=session_id))
        if gate.verdict is None:
            log("Gate ended without a verdict; asking it to answer from what it found")
            gate = _parse_result(await Runner.run_agent(agent, {"query": f"TASK: {instruction}\n\n{GATE_FINAL_ASK}"},
                                                        session=session_id))
    finally:
        dump_trajectory(agent, os.path.join(results_dir, "gate_trajectory.jsonl"), session_id)
    with open(os.path.join(results_dir, "gate.json"), "w", encoding="utf-8") as f:
        json.dump({"verdict": gate.verdict, "binding": binding, "output": gate.raw, "notes": gate.notes}, f, indent=2)
    log(f"Gate verdict={gate.verdict}")
    return gate
