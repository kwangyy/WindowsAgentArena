"""jiuwen/waa/gate.py: the read-only pre-task check on WAA.

A binding INFEASIBLE verdict ends a task with no agent run, so what stops a run must be
exactly "INFEASIBLE with evidence and a reason"; and the gate must not be able to change
the VM, so its file tools take paths, never commands. The file tools are run for real on
this Windows host through the same LocalGuest the backend tests use.

    .venv/Scripts/python.exe -m pytest tests/test_jiuwen_waa_gate.py
"""
from __future__ import annotations

import asyncio
import os
import sys

import pytest

try:
    from jiuwen.waa.gate import make_gate_tools, parse_gate_output
    from jiuwen.waa.tools import INTEGRITY_REFUSAL
    from test_jiuwen_waa_backend import LocalGuest, RecordingGuest, backend_with
except ImportError as exc:
    pytest.skip(f"needs openjiuwen[cua,observability] ({exc})", allow_module_level=True)

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="runs the gate's scripts on this Windows host")

WITH_EVIDENCE = """VERDICT: INFEASIBLE
### Probe evidence
- C:\\Users\\Docker\\Desktop\\report.xlsx: not found (list_files of the Desktop)
### Feasibility
INFEASIBLE: the workbook the task names does not exist anywhere on the machine.
"""


def call(tools, name, **inputs):
    t = next(t for t in tools if t.card.name == name)
    out = asyncio.run(t.invoke(inputs))
    return out.data if hasattr(out, "data") else str(out)


def test_binding_stops_only_on_infeasible_with_evidence_and_a_reason():
    assert parse_gate_output(WITH_EVIDENCE).binding_infeasible
    # A bare verdict is a guess: on a feasible task a binding stop scores 0, so it must not stop.
    assert not parse_gate_output("VERDICT: INFEASIBLE\nthe feature seems missing").binding_infeasible
    no_reason = WITH_EVIDENCE.split("### Feasibility")[0] + "### Feasibility\n"
    assert not parse_gate_output(no_reason).binding_infeasible
    assert not parse_gate_output(WITH_EVIDENCE.replace("INFEASIBLE\n###", "FEASIBLE\n###", 1)).binding_infeasible


def test_no_verdict_is_not_infeasible_and_the_reason_is_the_feasibility_section():
    assert parse_gate_output("I looked around.").verdict is None
    assert parse_gate_output(WITH_EVIDENCE).infeasible_reason.startswith("INFEASIBLE: the workbook")


def test_handoff_tells_the_agent_to_verify_an_infeasible_verdict_not_obey_it():
    query = parse_gate_output(WITH_EVIDENCE).handoff("Sum column B of report.xlsx.")
    assert query.startswith("Sum column B of report.xlsx.")
    assert "verify it" in query and "### Probe evidence" in query
    assert parse_gate_output("no sections").handoff("task") == "task"


def test_only_the_binding_gate_gets_a_shell():
    backend = backend_with(RecordingGuest())
    assert "probe_powershell" not in {t.card.name for t in make_gate_tools(backend, set(), binding=False)}
    assert "probe_powershell" in {t.card.name for t in make_gate_tools(backend, set(), binding=True)}


def test_probe_powershell_refuses_to_fetch_the_benchmark():
    guest = RecordingGuest()
    tools = make_gate_tools(backend_with(guest), set(), binding=True)
    assert call(tools, "probe_powershell", script="iwr https://github.com/microsoft/WindowsAgentArena") \
        == INTEGRITY_REFUSAL
    assert guest.calls == []  # the VM never saw it


@windows_only
def test_file_tools_read_real_files_and_a_quote_in_a_path_stays_a_path(tmp_path):
    (tmp_path / "notes.txt").write_text("line one\nline two\n", encoding="utf-8")
    (tmp_path / "fake.xlsx").write_bytes(b"%PDF-1.7 not a workbook")
    tools = make_gate_tools(backend_with(LocalGuest()), set(), binding=False)

    assert "notes.txt" in call(tools, "list_files", path=str(tmp_path))
    assert "line two" in call(tools, "read_file", path=str(tmp_path / "notes.txt"))
    assert "25 50 44 46" in call(tools, "file_type", path=str(tmp_path / "fake.xlsx"))  # %PDF, whatever the name

    canary = tmp_path / "canary"
    hostile = f"x'); New-Item -ItemType File -Path '{canary}'; ('"
    call(tools, "read_file", path=hostile)
    assert not os.path.exists(canary)  # the path was looked up, not run
