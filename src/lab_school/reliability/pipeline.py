"""Синхронный координатор CLI. Путь исполнения переиспользует адаптеры ЛР 3."""
from __future__ import annotations

import ast
from collections.abc import Callable
from time import sleep, time

from ..jobs.adapters import AnalysisInput, ProcessAnalyzer, analyze_sync
from ..jobs.executor import JobExecutor, Runner
from ..jobs.model import AnalysisJob, TERMINAL
from ..models import AnalysisReport
from .journal import Run, SQLiteJournal
from .policy import PermanentInputError


def analyze_reliable(value: AnalysisInput) -> AnalysisReport:
    for submission in (value.submission, value.peer):
        if submission is None:
            continue
        try:
            ast.parse(submission.code)
        except (SyntaxError, ValueError, RecursionError):
            raise PermanentInputError("Код не разобран синтаксически") from None
    return analyze_sync(value)


def execute_pipeline(journal: SQLiteJournal, run: Run, *, runner: Runner | None = None,
                     lease_seconds: float = 5, after_compute: Callable[[AnalysisJob, AnalysisReport], None] | None = None,
                     after_commit: Callable[[], None] | None = None,
                     after_worker_save: Callable[[], None] | None = None,
                     random_value: Callable[[], float] | None = None) -> dict:
    delegate = runner or ProcessAnalyzer(journal, analyze_reliable, private_errors=True)
    with JobExecutor(journal, delegate, concurrency_limit=1, queue_limit=1, lease_seconds=lease_seconds,
                     after_compute=after_compute, private_errors=True) as executor:
        while True:
            instant = time()
            journal.recover_expired(instant)
            tasks = [task for task in journal.tasks(run) if task.status not in TERMINAL]
            if not tasks:
                break
            progressed = False
            for task in tasks:
                attempt = journal.plan_attempt(run, task.job_id, time())
                if attempt is None:
                    continue
                physical = journal.find_key(attempt.worker_key)
                if physical is None:
                    physical = executor.submit(task.spec, attempt.worker_key, timeout_s=run.timeout_s)
                if physical.status == "pending":
                    executor.schedule(physical.job_id)
                    executor.wait()
                physical = journal.get_job(physical.job_id)
                if physical.status not in TERMINAL:
                    continue
                if after_worker_save is not None and physical.status == "succeeded":
                    after_worker_save()
                if journal.reconcile(run, attempt, time(), random_value=random_value):
                    progressed = True
                    if after_commit is not None and physical.status == "succeeded":
                        after_commit()
            if not progressed:
                sleep(0.05)
    return journal.diagnostics(run)
