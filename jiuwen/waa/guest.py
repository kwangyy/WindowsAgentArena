"""Blocking client for the WAA guest server (a Windows 11 VM).

Same HTTP contract as OSWorld's guest (cua_bridge.desktop.Guest): POST /execute
takes {"command": argv, "shell": bool} and answers {status, output, error,
returncode}. Two differences on WAA's side: it ignores a "timeout" field (its
subprocess timeout is fixed at 120 s), and there is no bash, so scripts run as
PowerShell or as Python.
"""
from __future__ import annotations

import base64
import json

import requests

from jiuwen.cua_bridge.desktop import Guest

_GUEST_TIMEOUT_S = 120  # WAA's /execute: subprocess.run(..., timeout=120)
_HTTP_GRACE_S = 10

# Runs in the guest; B64 and TIMEOUT are filled in. Starts in the user's home folder.
_PS_WRAPPER = r"""
import base64, json, os, subprocess
script = base64.b64decode(B64).decode("utf-8")
prelude = "[Console]::OutputEncoding = [Text.Encoding]::UTF8\n$OutputEncoding = [Text.Encoding]::UTF8\n"
try:
    p = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", prelude + script],
                       capture_output=True, timeout=TIMEOUT, cwd=os.path.expanduser("~"))
    r = {"returncode": p.returncode, "stdout": p.stdout.decode("utf-8", "replace"),
         "stderr": p.stderr.decode("utf-8", "replace")}
except subprocess.TimeoutExpired as e:
    r = {"returncode": -1, "stdout": (e.stdout or b"").decode("utf-8", "replace"),
         "stderr": "timed out after TIMEOUT s; the command was killed"}
print(json.dumps(r))
"""


class WinGuest(Guest):
    """Guest for a Windows VM. screenshot() and screen_size() are inherited unchanged."""

    def run(self, argv: list[str]) -> str:
        """Run argv in the VM (no shell); return stdout. Raises on transport failure or a non-zero exit."""
        resp = requests.post(f"{self.http_server}/execute", json={"command": argv, "shell": False},
                             timeout=_GUEST_TIMEOUT_S + _HTTP_GRACE_S)
        try:
            body = resp.json()
        except ValueError:
            body = {}
        if resp.status_code != 200 or body.get("status") != "success":
            raise RuntimeError(f"guest /execute failed: {body.get('message') or resp.text[:300]}")
        if int(body.get("returncode", -1)) != 0:
            raise RuntimeError(f"guest command exited {body.get('returncode')}: {(body.get('error') or '')[:300]}")
        return body.get("output") or ""

    def ps(self, script: str) -> str:
        """Run a PowerShell script in the VM; a failing cmdlet is an error, not a silent success."""
        return self.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                         "$ErrorActionPreference = 'Stop'\n" + script])

    def py(self, code: str) -> str:
        """Run Python code in the VM. The argv goes straight to CreateProcess, so no shell quoting is involved."""
        return self.run(["python", "-c", code])

    def powershell(self, script: str, timeout_s: int = 100) -> dict:
        """Run an agent's PowerShell script; return {returncode, stdout, stderr} instead of raising.

        The guest server decodes child output in the VM's ANSI code page, which
        mangles anything else, so a Python wrapper in the guest runs PowerShell with
        UTF-8 output and prints the result as ASCII-only JSON. Its own timeout stays
        under the server's fixed 120 s so the agent gets a clear answer, not an HTTP error.
        """
        timeout_s = max(1, min(int(timeout_s), _GUEST_TIMEOUT_S - 10))
        b64 = base64.b64encode(script.encode("utf-8")).decode("ascii")
        # TIMEOUT first: base64 text can itself contain the letters "TIMEOUT".
        out = self.py(_PS_WRAPPER.replace("TIMEOUT", str(timeout_s)).replace("B64", repr(b64)))
        return json.loads(out.strip().splitlines()[-1])

    def sh(self, script: str, timeout: int = 30) -> str:
        raise NotImplementedError("the WAA guest has no bash; use ps() or py()")


__all__ = ["WinGuest"]
