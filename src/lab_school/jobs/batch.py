"""Пакетный запуск с обратным давлением на производителя."""
from collections.abc import Callable, Iterable
from dataclasses import asdict

from .executor import JobExecutor
from .model import AnalysisJob, AnalysisSpec, QueueFull


def wait_admit(executor: JobExecutor, operation: Callable[[], AnalysisJob]) -> AnalysisJob:
    while True:
        try:
            return operation()
        except QueueFull:
            executor.wait_for_space()


def run_batch(executor: JobExecutor, requests: Iterable[tuple[AnalysisSpec, str, float]]) -> list[AnalysisJob]:
    identifiers = []
    for spec, key, timeout_s in requests:
        job = wait_admit(executor, lambda: executor.submit(spec, key, timeout_s=timeout_s))
        identifiers.append(job.job_id)
    executor.wait()
    return [executor.repository.get_job(job_id) for job_id in identifiers]


def job_view(job: AnalysisJob) -> dict:
    public = asdict(job)
    for field in ("owner", "lease_until", "spec"):
        public.pop(field)
    return public
