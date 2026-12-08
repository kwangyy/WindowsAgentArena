#!/usr/bin/env python3
"""The agent half of run_task_waa.py: openjiuwen's cua agent on a WAA (Windows 11) VM.

A copy of jiuwen/openjiuwen_agent.py cut down to what works on a Windows guest.
The model setup and agent-core's base prompt are imported from it, so both
benchmarks call the model the same way; everything that assumed Ubuntu is replaced:

- GUI: agent-core's cua tools through jiuwen/waa's WindowsBackend (win32, not X11).
- Shell: a hidden `powershell` tool, in place of bash typed into a visible terminal
  and openjiuwen's sysop file tools (whose providers are POSIX shell: find, base64).
- close_window over WM_CLOSE; declare_infeasible as on OSWorld 1.0 (13 WAA tasks are infeasible).
- Prompt: Windows wording and the task rules that hold on Windows.

Not ported yet, so not offered: the gate, inject-skills and skills (jiuwen/skills are
Ubuntu how-tos), env snapshot, completion confirmation, browser agent, paid search, RSI.
settings.json records the run's configuration, so these runs are never confused with OSWorld ones.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import uuid

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from openjiuwen.core.runner.runner import Runner  # noqa: E402
from openjiuwen.harness.subagents.cua_agent import create_cua_agent  # noqa: E402

from jiuwen.cua_bridge.auto_observe import AUTO_OBSERVE_PROMPT, install_auto_observe  # noqa: E402
from jiuwen.cua_bridge.native_screenshots import install_native_screenshots  # noqa: E402
from jiuwen.cua_bridge.triple_click import install_triple_click  # noqa: E402
from jiuwen.agent_base import (CUA_CAPABILITIES, EXIT_AGENT_ERROR, FALLBACK_MODEL,  # noqa: E402
                               PROVIDER_PREFERENCE, REASONING_EFFORT, base_prompt, build_model)
from jiuwen.rails import (AutosaveReminderRail, GateNotesRail, GuiStepCapRail, ModelFallbackRail, ObservationLoopRail,  # noqa: E402
                          RequestSizeRail, StatusMarkerRail, TrajectoryStreamRail, disable_repeat_failure_rail,
                          dump_trajectory)
from jiuwen.rails.gui_step_cap_rail import BUDGET_PROMPT  # noqa: E402
from jiuwen.run_switches import SWITCHES, code_versions, fingerprint  # noqa: E402
from jiuwen.tools.infeasible import MARKER_NAME, DeclareInfeasibleTool  # noqa: E402
from jiuwen.waa.backend import install_waa_backend  # noqa: E402
from jiuwen.waa.gate import make_gate_tools, run_gate  # noqa: E402
from jiuwen.waa.tools import make_waa_tools, source_hits  # noqa: E402

# The run_switches switches whose code is platform-neutral or ported here; same names and defaults as OSWorld's.
PORTED_SWITCHES = ("keep-dialog-focus", "focus-check", "auto-observe", "budget-notice", "status-markers",
                   "autosave-reminder", "observation-reminder", "failure-reminder", "gate", "gate-binding",
                   "gate-notes")

PROMPT_ADDENDUM = (
    "\n\nThis computer is a Windows 11 virtual machine and you are its only user; kill_app does not exist here. "
    "Web pages in Chrome and Edge are your job too: drive them with these tools. "
    "Perceive with list_windows, get_window_state and zoom. Act on the GUI with click, double_click, triple_click, "
    "right_click, type_text, press_key, hotkey, scroll, drag and move_cursor. Start apps with launch_app -- name "
    "is the program (notepad, mspaint, msedge, chrome, code, soffice, vlc) or its full path; flags and files go "
    "in additional_arguments -- and raise them with bring_to_front; close windows with close_window. "
    "powershell runs a hidden PowerShell and returns its output but no screenshot, so it is the fast path for "
    "files on disk, searches, and reading settings and the registry; anything that must happen inside an open "
    "application window (menus, dialogs, on-canvas edits) goes through the GUI input tools instead. "
    "Work until the task's end state is reached and saved, then stop and summarize."
)

# The OSWorld agent's TASK_RULES that do not depend on Ubuntu, reworded for Windows. Left out:
# the visible-terminal rules (there is no visible terminal here), inspect_file and the PDF-form rule.
TASK_RULES = (
    "\n\nHow to carry out the task:\n"
    "- A task worded as a question or a request for advice (\"How do I ...?\", \"Is there a way to ...?\") is "
    "still a request to do it: make the change on the computer, do not only explain how.\n"
    "- If the application the task is about is already open, work in that window: open files with its own "
    "File > Open and change its own settings. Do not start a second instance or relaunch it with the file -- "
    "the task is checked against the one that was open.\n"
    "- Change the content that is there; do not invent text, items or values the user did not give. When "
    "correcting or reformatting, change only what is wrong and leave what already complies exactly as it is.\n"
    "- Write only what the task asks for, where it asks: a cell or field the task does not name stays empty. A "
    "value you write into a table has the type of the column's existing cells.\n"
    "- When the task does not say where a new file goes, save it next to the file being processed, often on the "
    "Desktop. Use the name the task gives exactly (case, spaces, extension). Do not create a new folder for it.\n"
    "- If the route the task names is blocked -- a site refuses you or shows a human-verification check, a dialog "
    "keeps failing -- do not switch to another site, program or source to make the result look done. Retry a few "
    "times, then stop and say what blocked you. A blocked route is not an infeasible task.\n"
    "- What is on screen when you start is part of the task: when the task says \"this\" or \"the file\" without "
    "naming it, it means what is open.\n"
    "- A date given relative to today is counted from this computer's own clock: run Get-Date first.\n"
    "- Files the task only moves, copies, renames or extracts stay byte-identical; when the task says rename, "
    "rename in place.\n"
    "- Change settings where the application itself records them (its own settings dialog or documented config "
    "file), not through a look-alike. Settings that apps keep in files (Chrome, Edge, VS Code, VLC) are confirmed "
    "by reading those files.\n"
    "- LibreOffice application settings (anything under Tools > Options) are kept in its user profile "
    "(registrymodifications.xcu under %APPDATA%\\LibreOffice): set them in Tools > Options and press OK.\n"
    "- When the task points to an instructions or example file, do every item in it.\n"
    "- In dialogs, type exact numbers into fields rather than dragging sliders, and confirm the dialog closed. "
    "When LibreOffice asks whether to keep the current format on saving a .docx/.xlsx/.pptx, keep it."
)


def _attr(name: str) -> str:
    return name.replace("-", "_")


async def run(args: argparse.Namespace) -> None:
    server = f"http://localhost:{args.server_port}"
    with open(args.instruction_file, encoding="utf-8") as f:
        instruction = f.read()
    log = lambda message: print(message, flush=True)  # noqa: E731 - agent.log is a redirected pipe

    # The tools act on the VM, never on this host's own desktop.
    backend = install_waa_backend(server, keep_dialog_focus=args.keep_dialog_focus, focus_check=args.focus_check)
    install_triple_click()
    install_native_screenshots()
    if args.auto_observe:
        install_auto_observe()
    tools = make_waa_tools(backend, instruction) + [DeclareInfeasibleTool(args.results_dir)]

    trajectory_path = os.path.join(args.results_dir, "trajectory.jsonl")
    trajectory_rail = TrajectoryStreamRail(trajectory_path)
    primary = os.environ["MODEL_NAME"].strip().strip('"')
    fallback_rail = ModelFallbackRail([build_model(FALLBACK_MODEL)], names=[FALLBACK_MODEL]) \
        if FALLBACK_MODEL and FALLBACK_MODEL != primary else None
    rails = [trajectory_rail, RequestSizeRail(log)]
    if args.max_gui_steps:
        rails.append(GuiStepCapRail(args.max_gui_steps, notice=args.budget_notice, log=log))
    if args.autosave_every and args.autosave_reminder:
        rails.append(AutosaveReminderRail(args.autosave_every, log=log))
    if args.observation_limit and args.observation_reminder:
        rails.append(ObservationLoopRail(args.observation_limit, log=log))
    if fallback_rail:
        rails.append(fallback_rail)
    if not args.status_markers:
        rails.append(StatusMarkerRail())
    if not args.failure_reminder:
        disable_repeat_failure_rail()

    prompt = base_prompt(browser_agent=False) + PROMPT_ADDENDUM + TASK_RULES
    prompt += (BUDGET_PROMPT.format(limit=args.max_gui_steps) if args.budget_notice and args.max_gui_steps else "")
    prompt += AUTO_OBSERVE_PROMPT if args.auto_observe else ""

    settings = {**code_versions(REPO_ROOT), "benchmark": "waa",
                **{_attr(n): bool(getattr(args, _attr(n))) for n in PORTED_SWITCHES},
                **{k: getattr(args, k) for k in ("max_iterations", "max_gui_steps", "autosave_every",
                                                 "observation_limit", "snapshot_keep_last_k")},
                "model": primary, "reasoning_effort": REASONING_EFFORT or None,
                "fallback_model": FALLBACK_MODEL if fallback_rail else None,
                "prompt_sha": fingerprint({"prompt": prompt}),
                "tools_sha": fingerprint({"tools": [[t.card.name, getattr(t.card, "description", "")] for t in tools]})}
    settings["fingerprint"] = fingerprint(settings)
    with open(os.path.join(args.results_dir, "settings.json"), "w", encoding="utf-8") as f:
        json.dump(settings, f, indent=2)
    log(f"Settings fingerprint: {settings['fingerprint']} (settings.json)")

    session_id = f"waa-{args.task_id.replace('/', '-')}-cua-{uuid.uuid4().hex[:6]}"
    await Runner.start()
    # --gate: a read-only pass before the cua agent (jiuwen/waa/gate.py), as on OSWorld.
    gate = None
    if args.gate:
        try:
            gate = await run_gate(build_model(), instruction,
                                  tools=make_gate_tools(backend, source_hits(instruction), args.gate_binding),
                                  rails=[], workspace=os.path.join(args.workspace, "gate"),
                                  results_dir=args.results_dir, session_prefix=session_id, log=log,
                                  binding=args.gate_binding)
        except Exception as exc:  # noqa: BLE001 - a failed gate falls back to the plain cua agent
            log(f"WARNING: gate failed, running without it: {exc!r}")
        if gate and args.gate_binding and gate.binding_infeasible:
            # run_task_waa.py grades the marker as a final FAIL action, as for declare_infeasible.
            with open(os.path.join(args.results_dir, MARKER_NAME), "w", encoding="utf-8") as f:
                json.dump({"reason": gate.infeasible_reason, "by": "gate"}, f)
            log("Binding gate: INFEASIBLE with evidence; the cua agent does not run")
            await Runner.stop()
            return
        if gate and gate.notes and args.gate_notes:  # the notes before every model call, not only in the query
            rails.append(GateNotesRail(gate.notes))

    agent = create_cua_agent(
        build_model(),
        system_prompt=prompt,
        tools=tools,
        rails=rails,
        language="en",
        max_iterations=args.max_iterations or sys.maxsize,
        workspace=args.workspace,
        cua_capabilities=CUA_CAPABILITIES,
        parallel_tool_calls=False,  # GUI actions are order-dependent
        cua_snapshot_keep_last_k=args.snapshot_keep_last_k or sys.maxsize,
    )
    trajectory_rail.agent = agent

    result = None
    try:
        await agent.ensure_initialized()
        log(f"Running cua agent on WAA (model={primary}, provider={PROVIDER_PREFERENCE['order']}, "
            f"fallback={FALLBACK_MODEL if fallback_rail else 'none'}, "
            f"reasoning_effort={REASONING_EFFORT or 'provider default'}, "
            f"max_gui_steps={args.max_gui_steps or 'unlimited'})...")
        query = gate.handoff(instruction) if gate else instruction
        result = await Runner.run_agent(agent, {"query": query}, session=session_id)
        log(f"Agent result: {result}")
    finally:
        dump_trajectory(agent, trajectory_path, session_id)
        await Runner.stop()
    if isinstance(result, dict) and result.get("result_type") == "error":
        sys.exit(EXIT_AGENT_ERROR)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--server-port", type=int, required=True)
    parser.add_argument("--instruction-file", required=True)
    parser.add_argument("--results-dir", required=True)
    parser.add_argument("--max-iterations", type=int, default=0, help="0 = unlimited.")
    parser.add_argument("--max-gui-steps", type=int, default=100, help="GUI-action cap; 0 = no cap.")
    parser.add_argument("--autosave-every", type=int, default=6)
    parser.add_argument("--observation-limit", type=int, default=8)
    parser.add_argument("--snapshot-keep-last-k", type=int, default=3)
    parser.add_argument("--workspace", default=os.path.join(os.path.expanduser("~"), ".openjiuwen", "waa-cua"))
    for name in PORTED_SWITCHES:
        default, help_text = SWITCHES[name]
        parser.add_argument(f"--{name}", action=argparse.BooleanOptionalAction, default=default, help=help_text)
    asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    main()
