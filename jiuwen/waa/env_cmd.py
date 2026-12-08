"""Reset or grade one WAA task. Runs INSIDE the winarena container, from /client.

WAA's DesktopEnv lives in the container's /client (its own Python and deps), and
its package is named desktop_env like OSWorld's, so the host runner does not
import it: it runs this with `docker exec -w /client`.

    python /jiuwen_waa/env_cmd.py reset    <domain>/<task_id>
    python /jiuwen_waa/env_cmd.py evaluate <domain>/<task_id> [--fail]

The last stdout line is JSON. evaluate builds a fresh DesktopEnv: WAA's
evaluate() reads only the task's evaluator config and whether the last action
was FAIL (--fail: the agent declared the task infeasible), nothing reset() left
behind.
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.getcwd())  # /client
from desktop_env.envs.desktop_env import DesktopEnv  # noqa: E402  (WAA's, not OSWorld's)

VM_IP = "20.20.20.21"  # the Windows VM, as seen from inside the container
EXAMPLES = "evaluation_examples_windows/examples"


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("command", choices=["reset", "evaluate"])
    p.add_argument("task", help="<domain>/<task_id>")
    p.add_argument("--fail", action="store_true")
    args = p.parse_args()

    with open(os.path.join(EXAMPLES, args.task + ".json"), encoding="utf-8") as f:
        task = json.load(f)
    env = DesktopEnv(action_space="pyautogui", emulator_ip=VM_IP, require_a11y_tree=False)
    if args.command == "reset":
        env.reset(task_config=task)
        print(json.dumps({"ok": True, "instruction": task["instruction"]}))
        return
    env._set_task_info(task)
    if args.fail:
        env.action_history.append("FAIL")
    print(json.dumps({"score": float(env.evaluate())}))


if __name__ == "__main__":
    main()
