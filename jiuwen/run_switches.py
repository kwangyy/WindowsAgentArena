"""The run's switches, shared by run_parallel.py, run_task_verified.py and openjiuwen_agent.py.

A switch that defaults to True is part of the leaderboard configuration: a run
with no flags uses it, and --no-<name> turns it off for an A/B run. This module
imports nothing outside the standard library, so the host venv, the Verified
venv and .venv-cua can all load it.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
from importlib import metadata

SWITCHES = {
    "gate": (True, "Run a read-only pre-task check (feasibility) before the cua agent; see jiuwen/waa/gate.py."),
    "gate-binding": (True, "With --gate: probe_powershell, 20 calls, and an INFEASIBLE verdict with evidence ends the "
                           "task."),
    "keep-dialog-focus": (True, "Send keys to an open dialog of the target window instead of raising the window."),
    "auto-observe": (True, "Attach a fresh window screenshot to every GUI action result."),
    "inject-skills": (True, "Without a gate result: put the skills of the apps the task names or has open in "
                            "the system prompt."),
    "proxy": (True, "Tasks marked proxy: true go through the residential proxy in PROXY_CONFIG_FILE."),
    # On since multi_apps 09a37c51 (budget_1102): told the budget, the agent exported early and scored 0.897;
    # without it, two runs spent all 100 steps refining and never wrote the file.
    "budget-notice": (True, "Tell the model its GUI action budget before every model call."),
    "legacy-v1-rules": (False, "Use the earlier OSWorld 1.0 addendum instead of V1_RULES (A/B)."),
    "env-snapshot": (True, "Probe the guest at task start (OS, app versions, open windows, ~/Desktop, ~, date) and "
                           "put it in the system prompt; see jiuwen/env_snapshot.py."),
    "focus-check": (True, "After raising a window, wait for the window manager to report it active and refuse "
                          "the input when it never is."),
    "status-markers": (True, "Keep openjiuwen's success/failure emoji prefix on GUI action results the model reads (the cua rails "
                             "read it either way)."),
    "autosave-reminder": (True, "Remind the model to save its work every --autosave-every GUI actions."),
    "observation-reminder": (True, "Warn the model after --observation-limit observations in a row with no action."),
    "gate-notes": (True, "With --gate: repeat the gate's notes before every model call (they stay in the query)."),
    "failure-reminder": (True, "agent-core's CuaRepeatFailureRail: warn after 3 identical failed GUI calls, "
                               "refuse the call after 6."),
}

# --ablation <name>: shorthand for a set of switches turned off. What the run used is the switches,
# recorded in settings.json; the name is not passed on.
ABLATIONS = {
    # Probing before acting. Kept: list_skill/read_skill on demand and declare_infeasible.
    "probing": ("gate", "inject-skills", "env-snapshot"),
    # Verifying after acting. The completion-confirmation rail is already off by default.
    "verifying": ("auto-observe", "focus-check", "status-markers"),
    # State and context management: the reminders. The screenshot window is --snapshot-keep-last-k.
    "context": ("budget-notice", "autosave-reminder", "observation-reminder", "gate-notes", "failure-reminder"),
}


class _Ablation(argparse.Action):
    """Turn the preset's switches off where it appears; a switch flag given after it wins."""

    def __call__(self, parser, namespace, value, option_string=None):
        for name in ABLATIONS[value]:
            setattr(namespace, _attr(name), False)

DEFAULT_PROXY_CONFIG_FILE = "evaluation_examples/settings/proxy/dataimpulse.json"  # desktop_env/controllers/setup.py


def _attr(name: str) -> str:
    return name.replace("-", "_")


def add_switches(parser: argparse.ArgumentParser) -> None:
    for name, (default, help_text) in SWITCHES.items():
        parser.add_argument(f"--{name}", action=argparse.BooleanOptionalAction, default=default, help=help_text)
    parser.add_argument("--ablation", action=_Ablation, choices=sorted(ABLATIONS),
                        help="Turn off a group of switches (repeatable): "
                             + "; ".join(f"{k} = {', '.join(v)}" for k, v in ABLATIONS.items()) + ".")


def switch_flags(args: argparse.Namespace) -> list[str]:
    """Every switch spelled out, so a child process gets this run's values and not its own defaults.
    A namespace without a switch has its default."""
    return [f"--{name}" if getattr(args, _attr(name), default) else f"--no-{name}"
            for name, (default, _) in SWITCHES.items()]


def switch_values(args: argparse.Namespace) -> dict[str, bool]:
    return {_attr(name): bool(getattr(args, _attr(name), default)) for name, (default, _) in SWITCHES.items()}


def proxy_config_path(cwd: str) -> str:
    return os.path.join(cwd, os.environ.get("PROXY_CONFIG_FILE", DEFAULT_PROXY_CONFIG_FILE))


def proxy_hosts(cwd: str) -> list[str]:
    """host:port of every proxy in the config file; raises ValueError when there is no usable one."""
    path = proxy_config_path(cwd)
    try:
        with open(path, encoding="utf-8") as f:
            entries = json.load(f)
    except (OSError, ValueError) as exc:
        raise ValueError(f"cannot read the proxy config {path}: {exc}") from exc
    if not isinstance(entries, list) or not all(isinstance(e, dict) and e.get("host") and e.get("port")
                                                for e in entries) or not entries:
        raise ValueError(f"{path} must be a non-empty JSON list of {{host, port, username, password}}")
    # The repo's own template (the default path) passes the shape check but holds your_username / your_password.
    if any(not e.get("username") or not e.get("password") or str(e["username"]).startswith("your_")
           or str(e["password"]).startswith("your_") for e in entries):
        raise ValueError(f"{path} has no real username and password (the repo's template holds placeholders)")
    return sorted(f"{e['host']}:{e['port']}" for e in entries)


def proxy_problem(cwd: str) -> str:
    """"" when --proxy can work from cwd, else why not (DesktopEnv would only fail at a proxy task's setup)."""
    try:
        proxy_hosts(cwd)
    except ValueError as exc:
        return f"--proxy is on by default: {exc}. Set PROXY_CONFIG_FILE, or pass --no-proxy."
    return ""


def code_versions(repo_root: str) -> dict:
    """This checkout's commit (and whether tracked files differ from it) and the installed openjiuwen's commit."""
    def git(*argv: str) -> str:
        try:
            return subprocess.run(["git", "-C", repo_root, *argv], capture_output=True, text=True,
                                  timeout=20).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return ""

    try:
        direct = json.loads(metadata.distribution("openjiuwen").read_text("direct_url.json") or "{}")
        openjiuwen = direct.get("vcs_info", {}).get("commit_id") or metadata.version("openjiuwen")
    except (metadata.PackageNotFoundError, ValueError):
        openjiuwen = None
    return {"osworld_commit": git("rev-parse", "HEAD") or None,
            "osworld_dirty": bool(git("status", "--porcelain", "--untracked-files=no")),
            "openjiuwen_commit": openjiuwen}


def fingerprint(settings: dict) -> str:
    return hashlib.sha256(json.dumps(settings, sort_keys=True).encode("utf-8")).hexdigest()[:12]
