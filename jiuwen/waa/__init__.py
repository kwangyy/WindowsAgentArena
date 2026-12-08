"""jiuwen on Windows Agent Arena (WAA): the Windows counterpart of jiuwen/cua_bridge.

WAA's guest server (WindowsAgentArena/src/win-arena-container/vm/setup/server/main.py)
speaks the same /execute, /screenshot and /screen_size contract as OSWorld's, so the
transport is shared; what differs is the guest OS: PowerShell and win32 instead of
bash, xprop and wmctrl.
"""
