"""Run a list of WAA tasks through run_task_waa.py, several containers at a time.

    .venv\\Scripts\\python.exe -m jiuwen.waa.run_batch --storage <storage> --tag run1
    .venv\\Scripts\\python.exe -m jiuwen.waa.run_batch --storage <storage> --tag run1 --domain notepad --domain vlc
    .venv\\Scripts\\python.exe -m jiuwen.waa.run_batch --storage <storage> --tag smoke2 --limit 2 --smoke

Each task is one run_task_waa.py process with its own container; worker i publishes the guest
on port 5050+i and noVNC on 8006+i (watch worker 0 at http://localhost:8006). All containers
boot the same golden image with -snapshot, so they never write it.

Resumable: a task whose results\\waa\\<domain>_<task_id>_<tag>\\result.json exists is skipped, so
rerunning the same command after a crash or Ctrl+C picks up where it stopped, and also retries
every task that ended without a result.json (boot failure, crash, timeout). Such a task is an
error: it counts as 0 in the overall score and is listed in the summary.

Flags this script does not know go to run_task_waa.py (--smoke, --ram, ...) and from there to
agent_waa.py (--no-gate, --max-gui-steps 50, ...).

Summary: results\\waa\\summary_<tag>.json (per domain and overall), rewritten after every task.
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import subprocess
import sys
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

from jiuwen.waa.run_task_waa import REPO_ROOT, result_dir_name

TASK_LISTS = os.path.join(REPO_ROOT, "src", "win-arena-container", "client", "evaluation_examples_windows")
RESULTS = os.path.join(REPO_ROOT, "results", "waa")


def load_tasks(task_list: str, domains: list, limit: int) -> list:
    path = task_list if os.path.isfile(task_list) else os.path.join(TASK_LISTS, task_list)
    with open(path, encoding="utf-8") as f:
        by_domain = json.load(f)
    unknown = set(domains) - set(by_domain)
    if unknown:
        raise SystemExit(f"no such domain in {path}: {sorted(unknown)}; have {sorted(by_domain)}")
    tasks = [f"{d}/{t}" for d, ids in by_domain.items() if not domains or d in domains for t in ids]
    return tasks[:limit] if limit else tasks


def read_result(task: str, tag: str):
    path = os.path.join(RESULTS, result_dir_name(task, tag), "result.json")
    if not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def write_summary(tasks: list, tag: str, errors: dict) -> dict:
    per_domain = defaultdict(lambda: {"tasks": 0, "done": 0, "score": 0.0, "errors": 0})
    for task in tasks:
        d = per_domain[task.split("/")[0]]
        d["tasks"] += 1
        result = read_result(task, tag)
        if result is not None:
            d["done"] += 1
            d["score"] += float(result["score"])
        elif task in errors:
            d["errors"] += 1
    total = {k: sum(d[k] for d in per_domain.values()) for k in ("tasks", "done", "score", "errors")}
    summary = {
        "tag": tag,
        # success_rate counts every task in the list, unfinished ones as 0, as the benchmark reports it;
        # done_rate only the finished ones.
        "overall": {**total, "success_rate": total["score"] / total["tasks"] if total["tasks"] else 0.0,
                    "done_rate": total["score"] / total["done"] if total["done"] else 0.0},
        "domains": {k: {**v, "success_rate": v["score"] / v["tasks"]} for k, v in sorted(per_domain.items())},
        "errors": errors,
    }
    os.makedirs(RESULTS, exist_ok=True)
    with open(os.path.join(RESULTS, f"summary_{tag}.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2)
    return summary


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--storage", required=True, help="the prepared golden image folder (holds data.img)")
    p.add_argument("--tag", required=True, help="run name: results folders end in _<tag>; reuse it to resume")
    p.add_argument("--tasks", default="test_all.json", help="task list (WAA's evaluation_examples_windows/*.json or a path)")
    p.add_argument("--domain", action="append", default=[], help="only this domain (repeatable)")
    p.add_argument("--limit", type=int, default=0, help="only the first N tasks")
    p.add_argument("--workers", type=int, default=2, help="containers at once; each VM takes --ram (8G) of memory")
    p.add_argument("--time-budget", type=float, default=1800, help="seconds for each task's agent")
    p.add_argument("--boot-timeout", type=float, default=900)
    args, passthrough = p.parse_known_args()

    if "--smoke" not in passthrough and not os.environ.get("MODEL_NAME"):
        env_file = os.path.join(REPO_ROOT, ".env")
        if not (os.path.isfile(env_file) and any(line.startswith("MODEL_NAME=") for line in open(env_file, encoding="utf-8"))):
            raise SystemExit("MODEL_NAME is not set (environment or .env)")

    tasks = load_tasks(args.tasks, args.domain, args.limit)
    errors: dict = {}
    summary_path = os.path.join(RESULTS, f"summary_{args.tag}.json")
    todo = [t for t in tasks if read_result(t, args.tag) is None]
    print(f"{len(tasks)} tasks in the list, {len(tasks) - len(todo)} already done, {len(todo)} to run "
          f"with {args.workers} workers (tag {args.tag})", flush=True)

    slots: queue.Queue = queue.Queue()
    for i in range(args.workers):
        slots.put(i)
    lock = threading.Lock()
    finished = [0]
    started_at = time.monotonic()

    def run_one(task: str) -> None:
        slot = slots.get()
        try:
            results_dir = os.path.join(RESULTS, result_dir_name(task, args.tag))
            os.makedirs(results_dir, exist_ok=True)
            cmd = [sys.executable, "-m", "jiuwen.waa.run_task_waa", task, "--storage", args.storage,
                   "--tag", args.tag, "--guest-port", str(5050 + slot), "--vnc-port", str(8006 + slot),
                   "--time-budget", str(args.time_budget), "--boot-timeout", str(args.boot_timeout), *passthrough]
            # The runner's own limits come first; this only catches a hang outside them (docker, the grader).
            hard_limit = args.boot_timeout + args.time_budget + 900
            with open(os.path.join(results_dir, "run.log"), "w", encoding="utf-8") as log:
                try:
                    code = subprocess.run(cmd, cwd=REPO_ROOT, stdout=log, stderr=subprocess.STDOUT,
                                          env={**os.environ, "PYTHONIOENCODING": "utf-8"}, timeout=hard_limit).returncode
                except subprocess.TimeoutExpired:
                    code = "timeout"
            result = read_result(task, args.tag)
        finally:
            slots.put(slot)
        with lock:
            if result is None:
                errors[task] = f"no result (exit {code}); see {os.path.join(results_dir, 'run.log')}"
            else:
                errors.pop(task, None)
            finished[0] += 1
            summary = write_summary(tasks, args.tag, errors)
            o = summary["overall"]
            elapsed = (time.monotonic() - started_at) / 60
            print(f"[{finished[0]}/{len(todo)}] {task}: "
                  f"{'ERROR ' + str(code) if result is None else 'score ' + str(result['score'])} | "
                  f"overall {o['score']:.1f}/{o['tasks']} done {o['done']} errors {o['errors']} | {elapsed:.0f} min",
                  flush=True)

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for future in [pool.submit(run_one, t) for t in todo]:
            future.result()

    o = write_summary(tasks, args.tag, errors)["overall"]
    print(f"Done: success rate {o['success_rate']:.1%} ({o['score']:.1f}/{o['tasks']}), "
          f"{o['errors']} errors. Summary: {summary_path}", flush=True)


if __name__ == "__main__":
    main()
