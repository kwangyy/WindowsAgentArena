"""jiuwen/waa/backend.py: openjiuwen's cua tools acting on a WAA (Windows 11) VM.

The Linux backend's bash/xprop/wmctrl/xdotool calls mean nothing on a Windows
guest, so WindowsBackend replaces them with PowerShell and win32 run through
the guest's python. Two kinds of tests:

- with a recording guest: what the backend sends, and how it reads the replies;
- with a LocalGuest that runs the same argv on this machine instead of POSTing it
  (win32 only): the guest scripts really work on Windows, not just parse.

Needs openjiuwen[cua,observability] (agent-core develop) in .venv:
.venv/Scripts/python.exe -m pytest tests/test_jiuwen_waa_backend.py
"""
from __future__ import annotations

import json
import subprocess
import sys

import pytest

try:
    from jiuwen.waa import backend as wb
    from jiuwen.waa.backend import WindowsBackend
    from jiuwen.waa.guest import WinGuest
except ImportError as exc:
    pytest.skip(f"needs openjiuwen[cua,observability] ({exc})", allow_module_level=True)

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="runs the guest scripts on this Windows host")


class RecordingGuest(WinGuest):
    """Records every argv sent to /execute; answers from a canned reply."""

    def __init__(self, reply: str = "") -> None:
        super().__init__("http://guest.invalid")
        self.calls: list[list[str]] = []
        self.reply = reply

    def run(self, argv):
        self.calls.append(list(argv))
        return self.reply


class LocalGuest(WinGuest):
    """Runs the argv the backend would send to the VM on this machine instead."""

    def __init__(self) -> None:
        super().__init__("http://guest.invalid")

    def run(self, argv):
        argv = [sys.executable if argv[0] == "python" else argv[0], *argv[1:]]
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=60)
        if proc.returncode != 0:
            raise RuntimeError(f"guest command exited {proc.returncode}: {proc.stderr[:300]}")
        return proc.stdout


def backend_with(guest: WinGuest) -> WindowsBackend:
    b = WindowsBackend("http://guest.invalid")
    b.guest = guest
    return b


# ---------------------------------------------------------------- what is sent

def test_no_bash_reaches_a_windows_guest():
    # The Linux backend's sh() would send `bash -c ...`, which fails on every call in the VM.
    with pytest.raises(NotImplementedError):
        WinGuest("http://guest.invalid").sh("echo hi")


def test_list_windows_keeps_win32_stacking_order():
    # EnumWindows is top-to-bottom; the cua tools read z_index 0 as the window in front.
    reply = json.dumps([
        {"id": 0x10, "pid": 1, "app": "notepad.exe", "title": "a.txt - Notepad", "x": 0, "y": 0, "w": 800, "h": 600, "min": False},
        {"id": 0x20, "pid": 2, "app": "msedge.exe", "title": "Edge", "x": 5, "y": 5, "w": 900, "h": 700, "min": True},
    ])
    windows = backend_with(RecordingGuest(reply)).list_windows()
    assert [(w.window_id, w.z_index) for w in windows] == [(0x10, 0), (0x20, 1)]
    assert windows[1].minimized and not windows[1].is_on_screen  # a minimized window cannot be clicked
    assert windows[0].app_name == "notepad.exe"


def test_ascii_text_is_pyautogui_and_other_text_is_unicode_sendinput():
    g = RecordingGuest()
    b = backend_with(g)
    b.type_text("hello")
    b.type_text("café 東京")
    assert g.calls[0][:2] == ["python", "-c"] and "pyautogui.write('hello'" in g.calls[0][2]
    # pyautogui drops characters it cannot map; the second call must not go through it.
    assert "pyautogui" not in g.calls[1][2] and "KEYEVENTF_UNICODE" in g.calls[1][2]
    assert repr("café 東京") in g.calls[1][2]


def test_typed_text_is_never_rewritten_by_placeholder_filling():
    # Text naming another placeholder (INTERVAL) must reach the guest exactly as the agent wrote it.
    g = RecordingGuest()
    backend_with(g).type_text("set INTERVAL to 5 → done")
    code = g.calls[0][2]
    assert repr("set INTERVAL to 5 → done") in code
    compile(code, "<guest>", "exec")


def test_activate_passes_the_flags_into_the_guest_script():
    g = RecordingGuest("active\n")
    b = WindowsBackend("http://guest.invalid", keep_dialog_focus=True, focus_check=False)
    b.guest = g
    assert b.activate(0xABC) is True
    code = g.calls[0][2]
    assert "h = W.HWND(2748).value" in code and "if not False:" in code and "if True and fg" in code
    compile(code, "<guest>", "exec")


def test_activate_reports_failure_when_the_window_never_comes_forward():
    assert backend_with(RecordingGuest("")).activate(0x1) is False


def test_which_returns_none_when_the_program_is_missing():
    assert backend_with(RecordingGuest("")).which("nosuchprogram") is None


# ---------------------------------------------------------------- really on Windows

@windows_only
def test_window_listing_runs_on_windows():
    windows = backend_with(LocalGuest()).list_windows()
    assert isinstance(windows, list)
    for w in windows:
        assert w.title and w.window_id  # untitled windows are filtered out
        assert w.app_name != "" or w.pid == 0


@windows_only
def test_foreground_window_runs_on_windows():
    fg = backend_with(LocalGuest()).foreground_window_id()
    assert fg is None or fg > 0


@windows_only
def test_which_finds_programs_on_path_and_misses_absent_ones():
    b = backend_with(LocalGuest())
    found = b.which("notepad")
    assert found and found.lower().endswith("notepad.exe")
    assert b.which("definitely-not-a-program-xyz") is None


@windows_only
def test_launch_detaches_and_kill_stops_it_and_tolerates_a_gone_process():
    b = backend_with(LocalGuest())
    pid = b.launch([sys.executable, "-c", "import time; time.sleep(60)"])
    assert pid > 0
    b.kill(pid)  # raises if still alive after 5 s
    b.kill(pid)  # already gone: counts as killed, as on Linux


# ---------------------------------------------------------------- the agent's own tools

from jiuwen.waa.tools import INTEGRITY_REFUSAL, close_windows, run_powershell, source_hits  # noqa: E402


class FakeWindows(WindowsBackend):
    """Windows that disappear when closed, except the ones that put up a save dialog."""

    def __init__(self, windows, sticky=()):
        super().__init__("http://guest.invalid")
        self.windows = {w["id"]: w for w in windows}
        self.sticky = set(sticky)
        self.closed = []

    def list_windows(self):
        from openjiuwen.harness.tools.cua.backend import WindowInfo
        return [WindowInfo(window_id=w["id"], pid=1, app_name=w["app"], title=w["title"], x=0, y=0, width=1,
                           height=1, is_on_screen=True, minimized=False, z_index=i)
                for i, w in enumerate(self.windows.values())]

    def close(self, window_id):
        self.closed.append(window_id)
        if window_id not in self.sticky:
            del self.windows[window_id]


def test_powershell_refuses_to_fetch_the_benchmark_and_never_reaches_the_vm():
    # A score from a run that read WAA's own task files or graders says nothing about the agent.
    g = RecordingGuest()
    for script in ("git clone https://github.com/microsoft/WindowsAgentArena",
                   "iwr https://raw.githubusercontent.com/foo/windows-agent-arena/main/x.json",
                   r"Get-ChildItem -Recurse C: -Filter evaluation_examples_windows"):
        assert run_powershell(backend_with(g), script, 30) == INTEGRITY_REFUSAL
    assert g.calls == []


def test_powershell_allows_a_source_the_task_itself_names():
    instruction = "Open the WindowsAgentArena folder on the Desktop"
    g = RecordingGuest('{"returncode": 0, "stdout": "ok", "stderr": ""}')
    out = run_powershell(backend_with(g), "ls ~/Desktop/WindowsAgentArena", 30, source_hits(instruction))
    assert out != INTEGRITY_REFUSAL and "ok" in out


def test_close_window_closes_only_matches_and_reports_a_window_that_stays():
    b = FakeWindows([{"id": 1, "app": "notepad.exe", "title": "a.txt - Notepad"},
                     {"id": 2, "app": "soffice.bin", "title": "report.docx - LibreOffice Writer"},
                     {"id": 3, "app": "notepad.exe", "title": "b.txt - Notepad"}], sticky=[3])
    out = close_windows(b, "notepad", settle_s=0)
    assert b.closed == [1, 3]  # Writer untouched
    assert "b.txt - Notepad is still open" in out  # an unsaved file's dialog must not read as success


def test_close_window_with_no_match_closes_nothing_and_lists_what_is_open():
    b = FakeWindows([{"id": 1, "app": "notepad.exe", "title": "a.txt - Notepad"}])
    out = close_windows(b, "Paint", settle_s=0)
    assert b.closed == [] and "a.txt - Notepad" in out


@windows_only
def test_powershell_round_trips_unicode_exit_codes_and_stderr_on_windows():
    # WAA's server decodes output in the ANSI code page; the wrapper must still return the exact text.
    guest = LocalGuest()
    r = guest.powershell("Write-Output 'café 東京 ✓'; [Console]::Error.WriteLine('warn'); exit 3", 30)
    assert r["returncode"] == 3
    assert r["stdout"].strip() == "café 東京 ✓"
    assert "warn" in r["stderr"]


@windows_only
def test_powershell_timeout_is_reported_not_raised():
    r = LocalGuest().powershell("Start-Sleep -Seconds 10", 1)
    assert r["returncode"] == -1 and "timed out" in r["stderr"]
