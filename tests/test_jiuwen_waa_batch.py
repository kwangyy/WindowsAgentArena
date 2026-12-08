"""jiuwen/waa/run_batch.py: which tasks run, and how the reported score is computed.

The summary is the number a run is judged by, so unfinished tasks must count as 0 (the
benchmark's success rate is over all tasks), and every task needs its own results folder,
or one task's result.json would be read as another's and the task skipped on resume.

    .venv/Scripts/python.exe -m pytest tests/test_jiuwen_waa_batch.py
"""
from __future__ import annotations

import json
import os

import pytest

from jiuwen.waa import run_batch
from jiuwen.waa.run_task_waa import result_dir_name


def test_every_waa_task_gets_its_own_results_folder():
    tasks = run_batch.load_tasks("test_all.json", [], 0)
    assert len(tasks) == 154
    # ...-WOS and ...-2-WOS variants share their first 8 characters.
    assert len({result_dir_name(t, "run") for t in tasks}) == 154


def test_domain_filter_and_limit_and_unknown_domain():
    notepad = run_batch.load_tasks("test_all.json", ["notepad"], 0)
    assert notepad and all(t.startswith("notepad/") for t in notepad)
    assert len(run_batch.load_tasks("test_all.json", [], 5)) == 5
    with pytest.raises(SystemExit):
        run_batch.load_tasks("test_all.json", ["no_such_domain"], 0)


def test_summary_counts_errors_and_unfinished_tasks_as_zero(tmp_path, monkeypatch):
    monkeypatch.setattr(run_batch, "RESULTS", str(tmp_path))
    tasks = ["notepad/a", "notepad/b", "vlc/c", "vlc/d"]

    def finish(task, score):
        d = tmp_path / result_dir_name(task, "t")
        d.mkdir()
        (d / "result.json").write_text(json.dumps({"task": task, "score": score}), encoding="utf-8")

    finish("notepad/a", 1.0)
    finish("vlc/c", 0.0)
    summary = run_batch.write_summary(tasks, "t", {"notepad/b": "no result (exit 1)"})  # vlc/d never ran

    assert summary["overall"]["success_rate"] == 0.25  # 1 of 4, not 1 of the 2 that finished
    assert summary["overall"]["done_rate"] == 0.5
    assert summary["domains"]["notepad"] == {"tasks": 2, "done": 1, "score": 1.0, "errors": 1, "success_rate": 0.5}
    assert os.path.isfile(tmp_path / "summary_t.json")
    # Resume: a finished task has a result, an errored one does not, so a rerun retries only the latter.
    assert run_batch.read_result("notepad/a", "t") is not None
    assert run_batch.read_result("notepad/b", "t") is None
