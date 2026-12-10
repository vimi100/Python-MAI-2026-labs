"""Восстановление pending и новых попыток для прерванных заданий."""
from __future__ import annotations

from time import time

from .batch import wait_admit
from .executor import JobExecutor
from .model import AnalysisJob

RECOVERY_KEY_PREFIX = "resume:"


def resume(executor: JobExecutor) -> list[AnalysisJob]:
    store = executor.repository
    store.recover_expired(time())
    jobs = store.list_jobs()
    # Повторный resume на том же снимке не создаст вторую попытку.
    retry_keys = {job.idempotency_key for job in jobs}
    identifiers: list[str] = []
    for job in jobs:
        if job.status == "pending" and not job.idempotency_key.startswith("pipe:"):
            wait_admit(executor, lambda: executor.schedule(job.job_id))
            identifiers.append(job.job_id)
        elif job.status == "failed" and job.error_code == "interrupted" and not job.idempotency_key.startswith("pipe:"):
            key = f"{RECOVERY_KEY_PREFIX}{job.job_id}"
            if key not in retry_keys:
                retry = wait_admit(executor, lambda: executor.submit(job.spec, key, timeout_s=job.timeout_s))
                # При гонке submit может вернуть pending-запись другого resume.
                wait_admit(executor, lambda: executor.schedule(retry.job_id))
                identifiers.append(retry.job_id)
    executor.wait()
    return [store.get_job(job_id) for job_id in dict.fromkeys(identifiers)]
