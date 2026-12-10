"""Демонстрация: отмена зависшего процесса и чтение отчёта после перезапуска."""
from __future__ import annotations

import json
import multiprocessing as mp
import subprocess
import sys
import tempfile
from functools import partial
from pathlib import Path
from threading import Event

from lab_school.jobs.adapters import ProcessAnalyzer, make_spec
from lab_school.jobs.batch import job_view
from lab_school.jobs.executor import JobExecutor
from lab_school.jobs.sqlite_store import SQLiteJobRepository
from lab_school.parsing import decode_json, parse_assignments

ROOT = Path(__file__).resolve().parents[1]
ASSIGNMENTS = ROOT / "data/assignments.json"


def wait_until_cancelled(value, *, ready):
    ready.set()
    Event().wait()


def cli(*args):
    result = subprocess.run([sys.executable, "-m", "lab_school", *map(str, args)],
                            cwd=ROOT, capture_output=True, encoding="utf-8", timeout=15, check=True)
    return json.loads(result.stdout)


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="lab3-defense-") as directory:
        path = Path(directory) / "defense.sqlite"
        imported = cli("submit", ROOT / "data/submissions.jsonl", "--db", path)
        store = SQLiteJobRepository(path)
        submission = store.all()[0]
        assignment = next(a for a in parse_assignments(decode_json(ASSIGNMENTS.read_text(encoding="utf-8")))
                          if a.assignment_id == submission.assignment_id)
        spec = make_spec(submission, assignment, "length")
        entered = mp.get_context("spawn").Event()
        previous = {process.pid for process in mp.active_children()}
        with JobExecutor(store, ProcessAnalyzer(store, partial(wait_until_cancelled, ready=entered)),
                         concurrency_limit=1, queue_limit=1) as executor:
            job = executor.submit(spec, "demo-cancel", timeout_s=10)
            assert entered.wait(5), "Дочерний анализатор не запустился"
            before = cli("status", job.job_id, "--db", path)
            acknowledgement = cli("cancel", job.job_id, "--db", path)
            executor.wait()
        cancelled = store.get_job(job.job_id)
        assert before["status"] == "running" and acknowledgement["cancel_requested"]
        assert cancelled.status == "cancelled" and store.get_report(cancelled.job_id) is None
        assert not {p.pid for p in mp.active_children()} - previous

        batch_args = ("analyze", "--db", path, "--assignments", ASSIGNMENTS, "--submission-id",
                      submission.submission_id, "--analyzer", "length", "--idempotency-key", "demo-success")
        completed = cli(*batch_args)["jobs"][0]
        replayed = cli(*batch_args)["jobs"][0]
        reopened = cli("report", completed["job_id"], "--db", path)
        assert completed["status"] == "succeeded" and completed == replayed
        assert reopened["config_hash"] == completed["config_hash"]
        print(json.dumps({
            "imported": len(imported["accepted"]), "before_cancel": before["status"],
            "cancel_requested": acknowledgement["cancel_requested"], "cancelled": job_view(cancelled),
            "no_live_child_after_shutdown": True, "succeeded": completed,
            "replayed_same_job": completed["job_id"] == replayed["job_id"],
            "report_read_in_new_process": reopened,
        }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
