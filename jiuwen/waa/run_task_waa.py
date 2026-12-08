"""Run one Windows Agent Arena task in a fresh winarena container (the WAA twin of run_task_verified.py).

One container per task, booted from the prepared WAA golden image (vm/storage)
with QEMU's -snapshot: the guest's disk writes go to a temporary overlay and
vanish with the container, so every task starts from the clean image -- what
OSWorld's docker provider gives per task, and what WAA's own run.py does not
(it only closes apps between tasks). The golden image itself is never written.

Lifecycle: start container -> wait for the guest server -> reset the task
(env_cmd.py, inside the container) -> agent (agent_waa.py in .venv) ->
evaluate (env_cmd.py; FAIL first if the agent declared the task infeasible) -> remove.

    .venv\\Scripts\\python.exe -m jiuwen.waa.run_task_waa --storage D:\\waa\\storage notepad/<task_id>

Unknown flags go to agent_waa.py (--max-gui-steps 50, --no-auto-observe, ...).
Results: results\\waa\\<domain>_<task_id>[_<tag>]\\ (result.json, agent.log, trajectory.jsonl, settings.json).

--smoke runs the whole pipe without a model: it drives the VM through
WindowsBackend (screen size, screenshot, window list, foreground window) and
grades the untouched task, which should score 0.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
import uuid

import requests

MARKER_NAME = "infeasible.json"  # jiuwen/tools/infeasible.py's; not imported, it needs openjiuwen

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(os.path.dirname(HERE))
IMAGE = "windowsarena/winarena:latest"
# The image's own QEMU arguments (Dockerfile-WinArena ENV ARGUMENTS) plus -snapshot.
QEMU_ARGUMENTS = "-qmp tcp:0.0.0.0:7200,server,nowait -snapshot"


def docker(*args: str, check: bool = True, timeout: float = 600) -> str:
    proc = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout)
    if check and proc.returncode != 0:
        raise RuntimeError(f"docker {args[0]} failed ({proc.returncode}): {proc.stderr.strip()[:500]}")
    return proc.stdout


def start_container(name: str, storage: str, guest_port: int, vnc_port: int, ram: str, cpus: int) -> None:
    if not os.path.isfile(os.path.join(storage, "data.img")):
        raise SystemExit(f"{storage} has no data.img: prepare the WAA golden image first "
                         "(WindowsAgentArena/scripts/run-local.sh --prepare-image true)")
    docker("run", "-d", "--rm", "--name", name, "--platform", "linux/amd64",
           "--privileged",  # Docker Desktop: --device=/dev/kvm fails, the node is only visible privileged
           "--cap-add", "NET_ADMIN", "--stop-timeout", "120",
           "-e", f"RAM_SIZE={ram}", "-e", f"CPU_CORES={cpus}", "-e", f"ARGUMENTS={QEMU_ARGUMENTS}",
           "-p", f"{vnc_port}:8006", "-p", f"{guest_port}:5000",
           "-v", f"{os.path.abspath(storage)}:/storage",
           "-v", f"{HERE}:/jiuwen_waa:ro",
           "--entrypoint", "/bin/bash", IMAGE,
           "-c", "./entry.sh --prepare-image false --start-client false")


def wait_for_guest(name: str, timeout_s: float) -> None:
    """Wait until the guest server answers from inside the container, as WAA's entry_setup.sh does."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:  # -m: while Windows boots the connect hangs instead of failing
            code = docker("exec", name, "curl", "-s", "-m", "5", "-o", "/dev/null", "-w", "%{http_code}",
                          "20.20.20.21:5000/probe", check=False, timeout=30).strip()
        except subprocess.TimeoutExpired:
            code = ""
        if code == "200":
            return
        time.sleep(5)
    raise SystemExit(f"the guest server did not come up within {timeout_s:.0f}s; see `docker logs {name}`")


def check_host_reaches_guest(url: str) -> None:
    """The agent runs on the host, so the guest's :5000 must be reachable through the published port."""
    try:
        requests.get(f"{url}/probe", timeout=10).raise_for_status()
    except requests.RequestException as exc:
        raise SystemExit(f"the guest answers inside the container but not at {url} ({exc}); "
                         "the container does not forward the published port to the VM") from exc


def env_cmd(name: str, *args: str) -> dict:
    out = docker("exec", "-w", "/client", name, "python", "/jiuwen_waa/env_cmd.py", *args, timeout=900)
    return json.loads(out.strip().splitlines()[-1])


def smoke(url: str, results_dir: str) -> None:
    from jiuwen.waa.backend import WindowsBackend  # needs .venv's openjiuwen

    backend = WindowsBackend(url)
    print("screen size:", backend.screen_size(), flush=True)
    with open(os.path.join(results_dir, "smoke_screenshot.png"), "wb") as f:
        f.write(backend.screenshot())
    windows = backend.list_windows()
    for w in windows:
        print(f"  window {w.window_id:#x} pid={w.pid} {w.app_name!r} {w.title!r} "
              f"({w.x},{w.y} {w.width}x{w.height}) z={w.z_index} min={w.minimized}", flush=True)
    print("foreground:", backend.foreground_window_id(), flush=True)
    if windows:
        print("activate top window:", backend.activate(windows[0].window_id), flush=True)


def result_dir_name(task: str, tag: str = "") -> str:
    """<domain>_<task_id>[_<tag>]: the whole id, since variants share a prefix (...-WOS and ...-2-WOS)."""
    domain, task_id = task.split("/")
    return f"{domain}_{task_id}" + (f"_{tag}" if tag else "")


def run_agent(args: argparse.Namespace, instruction: str, results_dir: str) -> int:
    """The agent child (agent_waa.py) in .venv, as run_common.run_agent_child does for OSWorld."""
    instruction_file = os.path.join(results_dir, "instruction.txt")
    with open(instruction_file, "w", encoding="utf-8") as f:
        f.write(instruction)
    cmd = [args.agent_python, os.path.join(HERE, "agent_waa.py"), "--task-id", args.task,
           "--server-port", str(args.guest_port), "--instruction-file", instruction_file,
           "--results-dir", results_dir, *args.agent_args]
    with open(os.path.join(results_dir, "agent.log"), "w", encoding="utf-8") as log:
        proc = subprocess.Popen(cmd, cwd=REPO_ROOT, stdout=log, stderr=subprocess.STDOUT,
                                env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                                start_new_session=os.name != "nt")  # its own process group, to kill as one
        try:
            return proc.wait(timeout=args.time_budget or None)
        except subprocess.TimeoutExpired:
            if os.name == "nt":
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
            else:
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            print(f"Agent stopped at the {args.time_budget:.0f}s time budget.", flush=True)
            return -1


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("task", help="<domain>/<task_id> under WAA's evaluation_examples_windows/examples")
    p.add_argument("--storage", required=True, help="the prepared golden image folder (holds data.img)")
    p.add_argument("--smoke", action="store_true", help="exercise VM + backend + grader without a model")
    p.add_argument("--guest-port", type=int, default=5050)
    p.add_argument("--vnc-port", type=int, default=8006)
    p.add_argument("--ram", default="8G")
    p.add_argument("--cpus", type=int, default=8)
    p.add_argument("--boot-timeout", type=float, default=900)
    p.add_argument("--keep", action="store_true", help="leave the container running afterwards")
    p.add_argument("--agent-python", default=sys.executable, help="default: the Python running this script")
    p.add_argument("--time-budget", type=float, default=0, help="seconds for the agent; 0 = no limit")
    p.add_argument("--tag", default="", help="appended to the results folder name")
    args, args.agent_args = p.parse_known_args()  # the rest go to agent_waa.py (--max-gui-steps, --no-auto-observe, ...)

    if not args.smoke and not os.path.isfile(args.agent_python):
        raise SystemExit(f"no agent Python at {args.agent_python}: create .venv with openjiuwen[cua,observability] from agent-core develop")

    name = f"waa-{args.task.split('/')[-1][:8]}-{uuid.uuid4().hex[:6]}"
    url = f"http://localhost:{args.guest_port}"
    domain, task_id = args.task.split("/")
    results_dir = os.path.join(REPO_ROOT, "results", "waa",
                               result_dir_name(args.task, args.tag))
    os.makedirs(results_dir, exist_ok=True)
    marker = os.path.join(results_dir, MARKER_NAME)
    if os.path.exists(marker):
        os.remove(marker)

    start_container(name, args.storage, args.guest_port, args.vnc_port, args.ram, args.cpus)
    try:
        print(f"Container {name} up. Watch it live at http://localhost:{args.vnc_port}", flush=True)
        wait_for_guest(name, args.boot_timeout)
        check_host_reaches_guest(url)
        instruction = env_cmd(name, "reset", args.task)["instruction"]
        print(f"Reset. Instruction: {instruction}", flush=True)
        if args.smoke:
            smoke(url, results_dir)
            status = None
        else:
            status = run_agent(args, instruction, results_dir)
            print(f"Agent exited with {status} (log: {os.path.join(results_dir, 'agent.log')})", flush=True)
        infeasible = os.path.isfile(marker)  # declare_infeasible: graded as a final FAIL action, as on OSWorld 1.0
        score = env_cmd(name, "evaluate", args.task, *(["--fail"] if infeasible else []))["score"]
        print(f"Score: {score}" + (" (untouched task, expect 0)" if args.smoke else ""), flush=True)
        with open(os.path.join(results_dir, "result.json"), "w", encoding="utf-8") as f:
            json.dump({"task": args.task, "score": score, "mode": "smoke" if args.smoke else "agent",
                       "agent_exit": status, "declared_infeasible": infeasible}, f, indent=2)
    finally:
        if not args.keep:
            docker("rm", "-f", name, check=False)


if __name__ == "__main__":
    main()
