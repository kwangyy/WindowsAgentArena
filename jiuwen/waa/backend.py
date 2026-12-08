"""openjiuwen's cua DesktopBackend for a WAA guest (Windows 11).

Subclasses cua_bridge's OSWorldBackend: pointer, keyboard (ASCII), scroll and
screenshot calls are pyautogui in the guest either way and are inherited as-is.
Overridden here is everything the Linux backend does with bash, xprop, wmctrl,
xdotool, setsid and kill:

- windows come from win32 (EnumWindows, top-to-bottom), with the DWM frame
  bounds (the visible rect, without the invisible resize border) and cloaked
  (hidden UWP) windows left out;
- raising a window uses AttachThreadInput, because a fresh guest process does not
  own the foreground and SetForegroundWindow alone is refused;
- non-ASCII text goes through SendInput with KEYEVENTF_UNICODE (pyautogui types
  ASCII only);
- programs are resolved with Get-Command or the App Paths registry key (where
  chrome.exe and msedge.exe live), started detached, and stopped with Stop-Process.
"""
from __future__ import annotations

import json
import re
from typing import List, Optional, Sequence

from openjiuwen.harness.tools.cua.backend import WindowInfo

from jiuwen.cua_bridge.backend import _PY_HEADER, _TYPE_INTERVAL_S, OSWorldBackend, install_osworld_backend
from jiuwen.waa.guest import WinGuest

_ACTIVATE_TRIES = 15  # x 0.2 s, as on Linux

_WIN32_PRELUDE = r"""
import ctypes, json, time
from ctypes import wintypes as W
u = ctypes.windll.user32
k = ctypes.windll.kernel32
dwm = ctypes.windll.dwmapi
u.GetForegroundWindow.restype = W.HWND
u.GetWindow.restype = W.HWND
u.GetWindow.argtypes = [W.HWND, W.UINT]
"""

_LIST_WINDOWS = _WIN32_PRELUDE + r"""
def exe_of(pid):
    h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    buf = ctypes.create_unicode_buffer(1024)
    n = W.DWORD(1024)
    ok = k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n))
    k.CloseHandle(h)
    return buf.value.rsplit("\\", 1)[-1] if ok else ""

out = []
@ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
def visit(h, _):
    if not h or not u.IsWindowVisible(h):
        return True
    n = u.GetWindowTextLengthW(h)
    if not n or u.GetWindowLongW(h, -20) & 0x80:  # untitled, or WS_EX_TOOLWINDOW
        return True
    cloaked = ctypes.c_int(0)
    dwm.DwmGetWindowAttribute(h, 14, ctypes.byref(cloaked), 4)  # DWMWA_CLOAKED
    cls = ctypes.create_unicode_buffer(256)
    u.GetClassNameW(h, cls, 256)
    if cloaked.value or cls.value == "Progman":  # hidden UWP frames; the desktop itself
        return True
    title = ctypes.create_unicode_buffer(n + 1)
    u.GetWindowTextW(h, title, n + 1)
    r = W.RECT()
    if dwm.DwmGetWindowAttribute(h, 9, ctypes.byref(r), ctypes.sizeof(r)):  # DWMWA_EXTENDED_FRAME_BOUNDS
        u.GetWindowRect(h, ctypes.byref(r))
    pid = W.DWORD()
    u.GetWindowThreadProcessId(h, ctypes.byref(pid))
    out.append({"id": h, "pid": pid.value, "app": exe_of(pid.value), "title": title.value,
                "x": r.left, "y": r.top, "w": r.right - r.left, "h": r.bottom - r.top,
                "min": bool(u.IsIconic(h))})
    return True
u.EnumWindows(visit, 0)
print(json.dumps(out))
"""

# Formatted with TARGET (hwnd), TRIES, FOCUS_CHECK, KEEP_DIALOG_FOCUS.
_ACTIVATE = _WIN32_PRELUDE + r"""
h = W.HWND(TARGET).value
fg = u.GetForegroundWindow()
if KEEP_DIALOG_FOCUS and fg and fg != h and u.GetWindow(fg, 4) == h:  # GW_OWNER: a dialog of h has the focus
    print("active"); raise SystemExit
def raise_once():
    if u.IsIconic(h):
        u.ShowWindow(h, 9)  # SW_RESTORE
    cur = u.GetWindowThreadProcessId(u.GetForegroundWindow(), None)
    me = k.GetCurrentThreadId()
    attached = cur and cur != me and u.AttachThreadInput(me, cur, True)
    u.BringWindowToTop(h)
    u.SetForegroundWindow(h)
    if attached:
        u.AttachThreadInput(me, cur, False)
if fg != h:
    raise_once()
if not FOCUS_CHECK:
    print("active"); raise SystemExit
for _ in range(TRIES):
    if u.GetForegroundWindow() == h:
        print("active"); break
    time.sleep(0.2)
    raise_once()
"""

_FOREGROUND = _WIN32_PRELUDE + "print(u.GetForegroundWindow() or 0)\n"

# Formatted with TEXT. Newlines are Return presses, as in the Linux backend.
_TYPE_UNICODE = _WIN32_PRELUDE + r"""
class KI(ctypes.Structure):
    _fields_ = [("wVk", W.WORD), ("wScan", W.WORD), ("dwFlags", W.DWORD), ("time", W.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]
class MI(ctypes.Structure):  # only here so the union, and so INPUT, has its real size
    _fields_ = [("dx", W.LONG), ("dy", W.LONG), ("mouseData", W.DWORD), ("dwFlags", W.DWORD),
                ("time", W.DWORD), ("dwExtraInfo", ctypes.c_size_t)]
class IU(ctypes.Union):
    _fields_ = [("ki", KI), ("mi", MI)]
class INPUT(ctypes.Structure):
    _fields_ = [("type", W.DWORD), ("u", IU)]
def send(vk=0, scan=0, flags=0):
    i = INPUT(type=1)
    i.u.ki = KI(vk, scan, flags, 0, 0)
    if u.SendInput(1, ctypes.byref(i), ctypes.sizeof(INPUT)) != 1:
        raise SystemExit("SendInput was blocked")
for ch in TEXT:
    if ch == "\r":
        continue
    if ch == "\n":
        send(vk=0x0D); send(vk=0x0D, flags=2)
    else:
        data = ch.encode("utf-16-le")
        for i in range(0, len(data), 2):  # a surrogate pair is two units
            unit = int.from_bytes(data[i:i + 2], "little")
            send(scan=unit, flags=4); send(scan=unit, flags=4 | 2)  # KEYEVENTF_UNICODE (| KEYUP)
    time.sleep(INTERVAL)
"""


def _fill(template: str, **values) -> str:
    """Put Python literals into a guest script; repr() keeps any text safe to embed.
    One pass, so a value that contains another placeholder's name is left alone."""
    pattern = re.compile(r"\b(" + "|".join(map(re.escape, values)) + r")\b")
    return pattern.sub(lambda m: repr(values[m.group(1)]), template)


def _ps_quote(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


class WindowsBackend(OSWorldBackend):
    """openjiuwen DesktopBackend over the WAA guest's /execute endpoint."""

    def __init__(self, http_server: str, *, keep_dialog_focus: bool = False, focus_check: bool = True) -> None:
        super().__init__(http_server, keep_dialog_focus=keep_dialog_focus, focus_check=focus_check)
        self.guest = WinGuest(http_server)

    def _py(self, code: str) -> str:
        return self.guest.py(_PY_HEADER + code)

    # ------------------------------------------------------------------ windows

    def list_windows(self) -> List[WindowInfo]:
        windows = json.loads(self.guest.py(_LIST_WINDOWS) or "[]")  # top-to-bottom
        return [WindowInfo(window_id=w["id"], pid=w["pid"], app_name=w["app"], title=w["title"],
                           x=w["x"], y=w["y"], width=w["w"], height=w["h"], is_on_screen=not w["min"],
                           minimized=w["min"], z_index=i)
                for i, w in enumerate(windows)]

    def activate(self, window_id: int) -> bool:
        out = self.guest.py(_fill(_ACTIVATE, TARGET=int(window_id), TRIES=_ACTIVATE_TRIES,
                                  FOCUS_CHECK=self.focus_check, KEEP_DIALOG_FOCUS=self.keep_dialog_focus))
        return "active" in out

    def foreground_window_id(self) -> Optional[int]:
        return int(self.guest.py(_FOREGROUND).strip() or 0) or None

    def close(self, window_id: int) -> None:
        """Ask a window to close (WM_CLOSE), as its X button does: the app may still show a save dialog."""
        self.guest.py(f"import ctypes\nctypes.windll.user32.PostMessageW(ctypes.c_void_p({int(window_id)}), 0x0010, 0, 0)")

    # ------------------------------------------------------------------ input

    def type_text(self, text: str) -> None:
        if text.isascii():
            self._py(f"pyautogui.write({text!r}, interval={_TYPE_INTERVAL_S})")
            return
        self.guest.py(_fill(_TYPE_UNICODE, TEXT=text, INTERVAL=_TYPE_INTERVAL_S))

    # ------------------------------------------------------------------ processes

    def which(self, name: str) -> Optional[str]:
        q = _ps_quote(name)
        exe = _ps_quote(name if name.lower().endswith(".exe") else name + ".exe")
        out = self.guest.ps(
            # Only what CreateProcess can start: Get-Command also lists extensionless scripts
            # on PATH (Git's usr\bin\notepad), which launch() could not run.
            f"$c = Get-Command -Name {q} -CommandType Application -ErrorAction SilentlyContinue | "
            f"Where-Object {{ $_.Extension -in '.exe', '.com', '.bat', '.cmd' }} | Select-Object -First 1\n"
            f"if ($c) {{ $c.Source; exit 0 }}\n"
            f"foreach ($root in 'HKLM:', 'HKCU:') {{\n"
            f"  $p = Get-ItemProperty -Path (\"$root\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\App Paths\\\" + {exe}) "
            f"-ErrorAction SilentlyContinue\n"
            f"  if ($p -and $p.'(default)') {{ $p.'(default)'; exit 0 }}\n"
            f"}}\n"
            f"exit 0  # not found is an answer: without this the silenced lookup failure exits 1").strip()
        return out.splitlines()[0].strip('"') if out else None

    def launch(self, args: Sequence[str]) -> int:
        # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP: the app outlives the /execute call that started it.
        out = self.guest.py(
            "import os, subprocess\n"
            f"p = subprocess.Popen({list(args)!r}, cwd=os.path.expanduser('~'), close_fds=True,\n"
            "                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,\n"
            "                     creationflags=0x00000008 | 0x00000200)\n"
            "print(p.pid)")
        return int(out.strip())

    def kill(self, pid: int) -> None:
        # As on Linux: a process that is already gone counts as killed; one still alive after 5 s is an error.
        pid = int(pid)
        self.guest.ps(f"Stop-Process -Id {pid} -Force -ErrorAction SilentlyContinue\n"
                      f"foreach ($i in 1..25) {{ if (-not (Get-Process -Id {pid} -ErrorAction SilentlyContinue)) "
                      f"{{ exit 0 }}; Start-Sleep -Milliseconds 200 }}\nexit 1")


def install_waa_backend(server: str, *, keep_dialog_focus: bool = False, focus_check: bool = True) -> WindowsBackend:
    """install_osworld_backend, with the Windows backend in place of the Linux one."""
    backend = WindowsBackend(server, keep_dialog_focus=keep_dialog_focus, focus_check=focus_check)
    return install_osworld_backend(server, backend=backend)


__all__ = ["WindowsBackend", "install_waa_backend"]
